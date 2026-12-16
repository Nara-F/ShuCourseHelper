from __future__ import annotations

import os
import sys
from pathlib import Path

from .api import HelperAPI
from .shu_bridge import SHU_PORTAL_URL
from .storage import CourseStorage
from .updates import DesktopUpdates

APP_DIR = Path(__file__).resolve().parent
WEB_INDEX = APP_DIR / "web" / "index.html"
DB_NAME = "shucoursehelper.sqlite3"


def default_database() -> Path:
    # Preserve existing source checkouts, but keep new data out of the
    # installation directory (possibly read-only, or a frozen app bundle).
    legacy = APP_DIR.parent / "data" / DB_NAME
    if (APP_DIR.parent / "pyproject.toml").is_file() and legacy.is_file():
        return legacy
    if sys.platform == "win32":
        root = Path(os.environ.get("LOCALAPPDATA", ""))
        if not root.is_absolute():
            root = Path.home() / "AppData" / "Local"
        return root / "ShuCourseHelper" / DB_NAME

    root = Path(os.environ.get("XDG_DATA_HOME", ""))
    if not root.is_absolute():
        root = Path.home() / ".local" / "share"
    return root / "shucoursehelper" / DB_NAME


def _select_gui() -> str:
    if sys.platform == "win32":
        return "edgechromium"
    if sys.platform.startswith("linux"):
        try:
            from .gtk_portal import WebKit2
        except (ImportError, ValueError) as exc:
            raise RuntimeError(
                "缺少 GTK 3 或 WebKit2 4.1。请安装 python3-gi、gir1.2-webkit2-4.1"
                "（Arch 为 python-gobject、gtk3、webkit2gtk-4.1），"
                "并用 /usr/bin/python3 -m venv --system-site-packages 创建虚拟环境。"
            ) from exc
        if (WebKit2.get_major_version(), WebKit2.get_minor_version()) < (2, 40):
            raise RuntimeError("需要 WebKitGTK 2.40 或更高版本")
        return "gtk"
    raise RuntimeError(f"暂不支持当前平台 {sys.platform}，请使用 Linux 或 Windows")


def launch_app(db_path: Path | None = None, debug: bool = False) -> None:
    import webview

    gui = _select_gui()
    database = (db_path or default_database()).expanduser().resolve()
    database.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    api = HelperAPI(storage=CourseStorage(database))
    updates = DesktopUpdates(api.storage)
    portal_profile = database.with_name(f"{database.name}.portal")
    portal_profile.mkdir(mode=0o700, exist_ok=True)

    main_window = webview.create_window(
        title="ShuCourseHelper · 上海大学本研一体化选课助手",
        url=WEB_INDEX.as_uri(),
        width=1380,
        height=880,
        min_size=(760, 600),
        text_select=True,
    )
    # Passing the entire API object would make pywebview inspect SQLite and native UI objects.
    main_window.expose(
        updates.check_updates,
        updates.set_auto_update,
        updates.open_releases,
        api.get_app_state,
        api.set_mode,
        api.set_arrangement_strategy,
        api.get_portal_status,
        api.show_portal_window,
        api.hide_portal_window,
        api.toggle_portal_window,
        api.reload_portal,
        api.search_live_courses,
        api.fetch_live_search_breakdowns,
        api.scan_portal_page,
        api.fetch_live_selected,
        api.import_selected_courses,
        api.refresh_pool_breakdowns,
        api.refresh_round2_seats,
        api.import_courses,
        api.update_desire,
        api.update_manual_preset,
        api.update_probability_tier,
        api.delete_course,
        api.clear_courses,
        api.load_demo_data,
        api.preview_apply_arrangement,
        api.execute_apply_arrangement,
        api.sync_portal_clock,
        api.preview_round2_grab,
        api.start_round2_grab,
        api.cancel_round2_grab,
        api.get_round2_grab_status,
    )

    def check_renderer(renderer: str) -> bool:
        # pywebview can fall back to MSHTML or Qt, neither of which supports
        # the corresponding native pane. Abort before creating a window.
        return renderer == ("edgechromium" if gui == "edgechromium" else "gtkwebkit2")

    def attach_portal() -> None:
        # pywebview 6.2.1 runs before_show synchronously on the UI thread.
        try:
            if gui == "edgechromium":
                from .windows_portal import WindowsPortalPane as Pane
            else:
                from .gtk_portal import GtkPortalPane as Pane
            api.attach_portal(Pane(main_window.native, SHU_PORTAL_URL, portal_profile))
        except Exception as exc:
            # pywebview only logs exceptions raised by event handlers. Surface
            # this one when the user opens the portal, keeping offline mode usable.
            api.portal_error = f"教务页初始化失败：{exc}"
            raise

    main_window.events.initialized += check_renderer
    main_window.events.before_show += attach_portal
    webview.start(gui=gui, debug=debug)
    try:
        updates.install_on_exit(busy=api.selection_active())
    except Exception:
        api.storage.set_setting("update_failed", "1")
    if not check_renderer(webview.renderer):
        if gui == "edgechromium":
            raise RuntimeError("请安装 Microsoft Edge WebView2 Runtime 和 .NET Framework 4.8 后重试")
        raise RuntimeError("无法启动 GTK 3 和 WebKitGTK，请检查系统依赖")
