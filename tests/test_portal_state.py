import pytest

from shucoursehelper.shu_bridge import SHU_XK_PATH_KEYWORD, restorable_portal_url


PORTAL_URL = "https://jwxt.shu.edu.cn/"
COURSE_URL = f"{PORTAL_URL}jwglxt/xsxk/{SHU_XK_PATH_KEYWORD}"


def test_restorable_portal_url_keeps_course_menu_and_removes_session_arguments():
    visited = f"{COURSE_URL}?ticket=transient&gnmkdm=N253512&token=transient#details"

    assert restorable_portal_url(PORTAL_URL, visited) == f"{COURSE_URL}?gnmkdm=N253512"


def test_restorable_portal_url_accepts_configured_home():
    assert restorable_portal_url(PORTAL_URL, f"{PORTAL_URL}?ticket=transient#details") == PORTAL_URL


@pytest.mark.parametrize("query", ["gnmkdm=two%20words", "gnmkdm=N253512&gnmkdm=N253513"])
def test_restorable_portal_url_discards_an_invalid_or_ambiguous_course_menu(query):
    assert restorable_portal_url(PORTAL_URL, f"{COURSE_URL}?{query}") == COURSE_URL


@pytest.mark.parametrize("visited", [
    f"{PORTAL_URL}login?ticket=transient",
    f"{PORTAL_URL}jwglxt/xtgl/logout/logout.html",
    f"{PORTAL_URL}other/{SHU_XK_PATH_KEYWORD}",
    COURSE_URL.replace("jwxt.shu.edu.cn", "newsso.shu.edu.cn"),
    COURSE_URL.replace("jwxt.shu.edu.cn", "jwxt.shu.edu.cn.example.test"),
    COURSE_URL.replace("https://", "http://"),
])
def test_restorable_portal_url_rejects_non_portal_pages(visited):
    assert restorable_portal_url(PORTAL_URL, visited) is None


def test_profile_persists_only_safe_entry_and_survives_corruption(tmp_path):
    from shucoursehelper.portal import PortalPane

    def open_pane():
        return PortalPane(PORTAL_URL, tmp_path, lambda callback: callback())

    pane = open_pane()
    assert pane._entry_url == PORTAL_URL
    pane._save_entry_url(f"{COURSE_URL}?ticket=secret&gnmkdm=N253512")
    pane._save_entry_url("https://other.example/")
    assert open_pane()._entry_url == f"{COURSE_URL}?gnmkdm=N253512"
    entry = tmp_path / "last-page"
    assert entry.read_text(encoding="utf-8") == f"{COURSE_URL}?gnmkdm=N253512"
    entry.write_bytes(b"\xff")
    assert open_pane()._entry_url == PORTAL_URL
