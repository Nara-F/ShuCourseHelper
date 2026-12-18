"""Windows portal hosted beside pywebview's local WebView2 in the same form."""

from __future__ import annotations

import json
from concurrent.futures import Future, TimeoutError as FutureTimeout
from pathlib import Path
from urllib.parse import urlsplit

# Imported only after pywebview's Edge backend has loaded the .NET assemblies.
import System.Windows.Forms as Forms
from Microsoft.Web.WebView2.WinForms import CoreWebView2CreationProperties, WebView2
from System import Action, String
from System.Threading.Tasks import Task, TaskScheduler

from .portal import PortalPane
from .portal_failover import BACKUP_LOGIN
from .shu_bridge import JS_PATCH_NAVIGATION


class WindowsPortalPane(PortalPane):
    def __init__(self, window: Forms.Form, portal_url: str, profile: Path) -> None:
        super().__init__(portal_url, profile, lambda callback: window.BeginInvoke(Action(callback)))
        self._workspace = window.webview
        self._scheduler = TaskScheduler.FromCurrentSynchronizationContext()

        # A standalone control has no pywebview bridge and no access to the
        # workspace's Python API. Its persistent browser data belongs to this DB.
        props = CoreWebView2CreationProperties()
        props.UserDataFolder = str(profile / "webview2")
        # Searches and timeouts still use JS timers while the workspace is visible.
        props.AdditionalBrowserArguments = "--disable-background-timer-throttling"
        self._view = WebView2()
        self._view.CreationProperties = props
        self._view.Dock = Forms.DockStyle.Fill
        self._view.CoreWebView2InitializationCompleted += self._on_initialized

        toolbar = Forms.ToolStrip()
        toolbar.GripStyle = Forms.ToolStripGripStyle.Hidden

        def button(label, handler):
            item = Forms.ToolStripButton(label)
            item.Click += handler
            toolbar.Items.Add(item)
            return item

        button("返回课表", lambda *_: self.hide())
        toolbar.Items.Add(Forms.ToolStripLabel("上海大学教务"))
        self._back = button("后退", lambda *_: self._view.GoBack())
        self._forward = button("前进", lambda *_: self._view.GoForward())
        self._back.Enabled = self._forward.Enabled = False
        self._home = button("教务首页", lambda *_: self._view.CoreWebView2.Navigate(portal_url))
        self._reload = button("重新加载", lambda *_: self.reload())
        self._home.Enabled = self._reload.Enabled = False
        self._status = Forms.ToolStripLabel("正在加载教务…")
        toolbar.Items.Add(self._status)

        self._panel = Forms.Panel()
        self._panel.Visible = False
        self._panel.Dock = Forms.DockStyle.Fill
        self._panel.Controls.Add(self._view)
        self._panel.Controls.Add(toolbar)
        window.Controls.Add(self._panel)
        self._panel.BringToFront()
        self._initializing = False
        self._navigation_id = None
        self._process_error = ""
        self._process_exited = False

    def show(self) -> None:
        def reveal() -> None:
            if self.visible:
                return
            self._panel.Show()
            if not self._started and not self._initializing:
                self._initializing = True
                try:
                    self._view.EnsureCoreWebView2Async(None)
                except Exception:
                    self._initializing = False
                    self._panel.Hide()
                    raise
            self._workspace.Hide()
            self.visible = True

        self._on_ui(reveal)

    def hide(self) -> None:
        def reveal_workspace() -> None:
            self._panel.Hide()
            self._workspace.Show()
            self._workspace.Focus()
            self.visible = False

        self._on_ui(reveal_workspace)

    def reload(self) -> None:
        if self._started:
            self._on_ui(self._view.Reload)

    def open_backup(self) -> None:
        self._on_ui(lambda: self._view.CoreWebView2.Navigate(BACKUP_LOGIN))

    def _on_initialized(self, sender, args) -> None:
        if not args.IsSuccess:
            self._initializing = False
            self._status.Text = "教务初始化失败，请检查 WebView2 运行时和数据目录"
            return
        core = sender.CoreWebView2
        core.Settings.IsWebMessageEnabled = False
        core.Settings.IsPasswordAutosaveEnabled = False
        core.Settings.IsGeneralAutofillEnabled = False
        core.NewWindowRequested += self._on_new_window
        core.ProcessFailed += self._on_process_failed
        core.NavigationStarting += self._on_loading
        core.NavigationCompleted += self._on_loaded
        core.HistoryChanged += self._on_history_changed
        # WebView2 injects in all frames. Only change navigation in the top frame.
        script = "if (window === window.top) {\n" + JS_PATCH_NAVIGATION + "\n}"
        core.AddScriptToExecuteOnDocumentCreatedAsync(script).ContinueWith(
            Action[Task[String]](self._navigate_first_page), self._scheduler
        )

    def _navigate_first_page(self, task) -> None:
        if self._view.IsDisposed:
            return
        self._initializing = False
        if task.IsFaulted or task.IsCanceled:
            self._status.Text = "教务导航初始化失败，请重启应用"
            return
        self._started = True
        self._home.Enabled = self._reload.Enabled = True
        self._view.CoreWebView2.Navigate(self._entry_url)

    def _on_new_window(self, core, args) -> None:
        args.Handled = True
        if urlsplit(args.Uri).scheme in {"http", "https"}:
            core.Navigate(args.Uri)

    def _on_history_changed(self, core, _args) -> None:
        self._back.Enabled = core.CanGoBack
        self._forward.Enabled = core.CanGoForward

    def _on_process_failed(self, _core, args) -> None:
        kind = str(args.ProcessFailedKind)
        # Subframe and GPU failures do not imply that the top document died.
        message = {
            "BrowserProcessExited": "WebView2 浏览器进程已退出，请重启应用",
            "RenderProcessExited": "WebView2 渲染进程已退出，请重新加载教务",
            "RenderProcessUnresponsive": "WebView2 渲染进程暂时无响应",
        }.get(kind)
        if message:
            self._process_exited = kind != "RenderProcessUnresponsive"
            self._process_error = message
            self._status.Text = message

    def _on_loading(self, _core, args) -> None:
        self._navigation_id = args.NavigationId
        self._loading_url = args.Uri
        self._status.Text = "正在加载教务…"

    def _on_loaded(self, core, args) -> None:
        # A cancelled navigation can complete after the next one starts.
        # Its error must not redirect the new WebView2 document to BYXK.
        if args.NavigationId != self._navigation_id:
            return
        self._navigation_id = None
        if args.IsSuccess:
            self._process_exited = False
            self._process_error = ""
        network_error = str(args.WebErrorStatus) in {
            "Timeout", "ConnectionAborted", "ConnectionReset", "Disconnected",
            "CannotConnect", "HostNameNotResolved", "ServerUnreachable",
        }
        if self._handle_page_failure(
            getattr(self, "_loading_url", core.Source), getattr(args, "HttpStatusCode", 0),
            network_error=network_error,
        ):
            return
        self._status.Text = "" if args.IsSuccess else "教务加载失败，可重新加载"
        if args.IsSuccess:
            self._save_entry_url(core.Source)

    def evaluate_js(self, script: str) -> object:
        return self._evaluate(script, timeout_sec=5)

    def evaluate_async_js(self, body: str, timeout_sec: float) -> object:
        return self._evaluate(f"(async function() {{\n{body}\n}})()", timeout_sec)

    def _evaluate(self, expression: str, timeout_sec: float) -> object:
        self._check_script_thread()
        if self._navigation_id is not None:
            raise RuntimeError("WebView2 教务页正在跳转，等待加载完成")
        if self._process_exited:
            raise RuntimeError(self._process_error)
        # ExecuteScriptAsync returns an unresolved Promise as {}. Use WebView2's
        # in-process protocol API to await the actual result without polling.
        params = json.dumps({"expression": expression, "awaitPromise": True, "returnByValue": True})
        result: Future[str] = Future()

        def finish(task) -> None:
            try:
                reply = task.Result
                if self._process_error and not self._process_exited:
                    self._process_error = ""
                    if self._navigation_id is None:
                        self._status.Text = ""
                result.set_result(reply)
            except Exception as exc:
                result.set_exception(exc)

        def start() -> None:
            task = self._view.CoreWebView2.CallDevToolsProtocolMethodAsync("Runtime.evaluate", params)
            task.ContinueWith(Action[Task[String]](finish), self._scheduler)

        self._on_ui(start)
        try:
            reply = json.loads(result.result(timeout=timeout_sec))
        except FutureTimeout:
            raise TimeoutError(self._process_error or f"WebView2 脚本响应超时（>{timeout_sec:g}s）") from None
        if error := reply.get("exceptionDetails"):
            message = error.get("exception", {}).get("description") or error.get("text")
            raise RuntimeError(message or "教务脚本执行失败")
        return reply["result"].get("value")
