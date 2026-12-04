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
        js_api=api,
        width=1380,
        height=880,
        min_size=(1060, 680),
        text_select=True,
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
