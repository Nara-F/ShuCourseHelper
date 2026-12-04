from __future__ import annotations

from pathlib import Path

import webview

from .api import HelperAPI
from .shu_bridge import SHU_PORTAL_URL
from .storage import CourseStorage

APP_DIR = Path(__file__).resolve().parent
WEB_INDEX = APP_DIR / "web" / "index.html"
DEFAULT_DB = APP_DIR.parent / "data" / "shucoursehelper.sqlite3"


def launch_app(db_path: Path | None = None, debug: bool = False) -> None:
    storage = CourseStorage(db_path or DEFAULT_DB)
    api = HelperAPI(storage=storage)

    shutting_down = {"value": False}

    main_window = webview.create_window(
        title="ShuCourseHelper · 上海大学本研一体化选课助手",
        url=WEB_INDEX.as_uri(),
        width=1380,
        height=880,
        min_size=(760, 600),
        text_select=True,
    )
    # Passing the entire API object would make pywebview inspect SQLite and native GTK objects.
    main_window.expose(
        api.get_app_state,
        api.set_mode,
        api.get_portal_status,
        api.show_portal_window,
        api.hide_portal_window,
        api.toggle_portal_window,
        api.reload_portal,
        api.search_live_courses,
        api.scan_portal_page,
        api.fetch_live_selected,
        api.refresh_pool_breakdowns,
        api.import_courses,
        api.update_desire,
        api.delete_course,
        api.clear_courses,
        api.load_demo_data,
        api.preview_apply_arrangement,
        api.execute_apply_arrangement,
    )

    portal_window = webview.create_window(
        title="上海大学教务系统（登录与会话窗口 · 关闭即隐藏）",
        url=SHU_PORTAL_URL,
        width=1160,
        height=780,
        hidden=True,
        text_select=True,
    )

    api.attach_portal_window(portal_window)

    def on_portal_loaded() -> None:
        if api.bridge:
            api.bridge.patch_navigation()

    def on_portal_closing() -> bool:
        # Keep the SHU portal session alive when the user clicks X on the portal window;
        # only destroy it when the main app window is shutting down.
        if shutting_down["value"]:
            return True
        portal_window.hide()
        api._portal_visible = False
        try:
            main_window.evaluate_js("window.onPortalVisibilityChanged && window.onPortalVisibilityChanged(false);")
        except Exception:
            pass
        return False

    def on_main_closing() -> bool:
        shutting_down["value"] = True
        try:
            portal_window.destroy()
        except Exception:
            pass
        return True

    portal_window.events.loaded += on_portal_loaded
    portal_window.events.closing += on_portal_closing
    main_window.events.closing += on_main_closing

    webview.start(debug=debug)
