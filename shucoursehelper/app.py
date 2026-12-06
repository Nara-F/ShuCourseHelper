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
    from .gtk_portal import GtkPortalPane
    from gi.repository import GLib

    storage = CourseStorage(db_path or DEFAULT_DB)
    api = HelperAPI(storage=storage)
    database = storage.db_path.resolve()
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
    # Passing the entire API object would make pywebview inspect SQLite and native GTK objects.
    main_window.expose(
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

    def mount_portal() -> bool:
        api.attach_portal(GtkPortalPane(main_window.native, SHU_PORTAL_URL, portal_profile))
        return GLib.SOURCE_REMOVE

    def attach_portal() -> None:
        # Older pywebview versions dispatch before_show from a background thread.
        if GLib.MainContext.default().is_owner():
            mount_portal()
        else:
            GLib.idle_add(mount_portal)

    main_window.events.before_show += attach_portal
    webview.start(gui="gtk", debug=debug)
