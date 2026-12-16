from __future__ import annotations

import json
from concurrent.futures import Future, TimeoutError as FutureTimeout
from pathlib import Path
from urllib.parse import urlsplit

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("WebKit2", "4.1")

from gi.repository import Gio, GLib, Gtk, WebKit2

from .portal import PortalPane
from .portal_failover import BACKUP_LOGIN
from .shu_bridge import JS_PATCH_NAVIGATION


class GtkPortalPane(PortalPane):
    """Keep the portal and the local workspace in separate views of one GTK window."""

    def __init__(self, window: Gtk.Window, portal_url: str, profile: Path) -> None:
        super().__init__(portal_url, profile, GLib.idle_add)
        self._load_failed = False

        data_manager = WebKit2.WebsiteDataManager(
            base_data_directory=str(profile / "website-data"),
            base_cache_directory=str(profile / "cache"),
        )
        data_manager.set_persistent_credential_storage_enabled(False)
        data_manager.get_cookie_manager().set_persistent_storage(
            str(profile / "cookies.sqlite"), WebKit2.CookiePersistentStorage.SQLITE
        )

        manager = WebKit2.UserContentManager()
        manager.add_script(WebKit2.UserScript.new(
            JS_PATCH_NAVIGATION,
            WebKit2.UserContentInjectedFrames.TOP_FRAME,
            WebKit2.UserScriptInjectionTime.START,
            None,
            None,
        ))
        self._view = WebKit2.WebView(
            web_context=WebKit2.WebContext.new_with_website_data_manager(data_manager),
            user_content_manager=manager,
        )
        self._view.connect("decide-policy", self._keep_navigation_in_pane)
        self._view.connect("load-changed", self._on_load_changed)
        self._view.connect("load-failed", self._on_load_failed)
        self._view.connect("web-process-terminated", self._on_web_process_terminated)

        self._return_to_workspace = Gtk.Button(label="返回课表")
        self._return_to_workspace.connect("clicked", lambda _button: self.hide())
        self._history_back = Gtk.Button(label="后退", sensitive=False, tooltip_text="返回上一页")
        self._history_back.connect("clicked", lambda _button: self._view.go_back())
        self._history_forward = Gtk.Button(label="前进", sensitive=False, tooltip_text="前往下一页")
        self._history_forward.connect("clicked", lambda _button: self._view.go_forward())
        self._view.get_back_forward_list().connect("changed", self._update_history_buttons)
        home_button = Gtk.Button(label="教务首页", tooltip_text=self._portal_url)
        home_button.connect("clicked", self._go_home)
        reload_button = Gtk.Button(label="重新加载")
        reload_button.connect("clicked", lambda _button: self.reload())
        self._load_status = Gtk.Label()
        toolbar = Gtk.Box(spacing=10)
        toolbar.set_border_width(8)
        toolbar.pack_start(self._return_to_workspace, False, False, 0)
        toolbar.pack_start(Gtk.Label(label="上海大学教务"), False, False, 0)
        toolbar.pack_start(self._history_back, False, False, 0)
        toolbar.pack_start(self._history_forward, False, False, 0)
        toolbar.pack_start(home_button, False, False, 0)
        toolbar.pack_end(reload_button, False, False, 0)
        toolbar.pack_end(self._load_status, False, False, 0)

        portal = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        portal.pack_start(toolbar, False, False, 0)
        portal.pack_start(Gtk.Separator(), False, False, 0)
        portal.pack_start(self._view, True, True, 0)

        # pywebview creates its local scroller before the synchronous before_show hook.
        workspace = window.get_child()
        self._workspace_view = workspace.get_child()
        window.remove(workspace)
        self._stack = Gtk.Stack()
        self._stack.add_named(workspace, "workspace")
        self._stack.add_named(portal, "portal")
        window.add(self._stack)
        self._stack.show_all()
        self._stack.set_visible_child_name("workspace")

    def show(self) -> None:
        def reveal() -> None:
            if self.visible:
                return
            if not self._started:
                self._view.load_uri(self._entry_url)
                self._started = True
            self._stack.set_visible_child_name("portal")
            self.visible = True
            self._return_to_workspace.grab_focus()

        self._on_ui(reveal)

    def hide(self) -> None:
        def reveal_workspace() -> None:
            if self.visible:
                self._stack.set_visible_child_name("workspace")
                self.visible = False
                self._workspace_view.grab_focus()

        self._on_ui(reveal_workspace)

    def reload(self) -> None:
        self._on_ui(self._view.reload)

    def open_backup(self) -> None:
        self._on_ui(lambda: self._view.load_uri(BACKUP_LOGIN))

    def _go_home(self, _button: Gtk.Button) -> None:
        if self._view.get_uri() != self._portal_url or self._load_failed:
            self._view.load_uri(self._portal_url)

    def _update_history_buttons(self, *_change: object) -> None:
        self._history_back.set_sensitive(self._view.can_go_back())
        self._history_forward.set_sensitive(self._view.can_go_forward())

    def evaluate_js(self, script: str) -> object:
        return self._run_javascript(script, timeout_sec=5.0, await_promise=False)

    def evaluate_async_js(self, body: str, timeout_sec: float) -> object:
        """Run an async function body in the portal page and wait for its resolved value."""
        return self._run_javascript(body, timeout_sec=timeout_sec, await_promise=True)

    def _run_javascript(self, script: str, *, timeout_sec: float, await_promise: bool) -> object:
        self._check_script_thread()
        result: Future[object] = Future()
        cancellable = Gio.Cancellable()

        def finish(view: WebKit2.WebView, pending: Gio.AsyncResult) -> None:
            try:
                if await_promise:
                    value = view.call_async_javascript_function_finish(pending)
                else:
                    value = view.evaluate_javascript_finish(pending)
                if value.is_undefined() or value.is_null():
                    result.set_result(None)
                elif value.is_string():
                    result.set_result(value.to_string())
                else:
                    result.set_result(json.loads(value.to_json(0)))
            except Exception as exc:
                result.set_exception(exc)

        def start() -> None:
            if await_promise:
                self._view.call_async_javascript_function(script, -1, None, None, None, cancellable, finish)
            else:
                self._view.evaluate_javascript(script, -1, None, None, cancellable, finish)

        try:
            self._on_ui(start)
            return result.result(timeout=timeout_sec)
        except FutureTimeout:
            cancellable.cancel()
            if await_promise:
                raise TimeoutError(f"教务页面请求超时（>{timeout_sec:g}s）") from None
            raise TimeoutError("教务页响应超时，请尝试重新加载") from None

    @staticmethod
    def _keep_navigation_in_pane(view: WebKit2.WebView, decision: WebKit2.PolicyDecision, kind: WebKit2.PolicyDecisionType) -> bool:
        if kind != WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION:
            return False
        request = decision.get_navigation_action().get_request()
        decision.ignore()
        if urlsplit(request.get_uri()).scheme in {"http", "https"}:
            view.load_request(request)
        return True

    def _on_load_changed(self, _view: WebKit2.WebView, event: WebKit2.LoadEvent) -> None:
        if event == WebKit2.LoadEvent.STARTED:
            self._load_failed = False
            self._load_status.set_text("正在加载教务…")
        elif event == WebKit2.LoadEvent.FINISHED and not self._load_failed:
            resource = self._view.get_main_resource()
            response = resource.get_response() if resource else None
            if response and self._handle_page_failure(response.get_uri(), response.get_status_code()):
                return
            self._load_status.set_text("")
            self._save_entry_url(self._view.get_uri() or "")

    def _on_load_failed(self, _view: WebKit2.WebView, _event: WebKit2.LoadEvent, uri: str, error: GLib.Error) -> bool:
        self._load_failed = True
        network_error = error.matches(WebKit2.network_error_quark(), WebKit2.NetworkError.TRANSPORT) or any(
            error.matches(Gio.io_error_quark(), code) for code in (
                Gio.IOErrorEnum.TIMED_OUT, Gio.IOErrorEnum.HOST_NOT_FOUND, Gio.IOErrorEnum.HOST_UNREACHABLE,
                Gio.IOErrorEnum.NETWORK_UNREACHABLE, Gio.IOErrorEnum.CONNECTION_REFUSED, Gio.IOErrorEnum.BROKEN_PIPE,
            )
        )
        if self._handle_page_failure(uri, 0, network_error=network_error):
            return True
        self._load_status.set_text("教务加载失败，可重新加载")
        return False

    def _on_web_process_terminated(self, _view: WebKit2.WebView, _reason: WebKit2.WebProcessTerminationReason) -> None:
        self._load_failed = True
        self._load_status.set_text("教务页已停止，可重新加载")
