import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from shucoursehelper import app


@pytest.mark.parametrize(("platform", "variable", "folder", "fallback"), [
    ("linux", "XDG_DATA_HOME", "shucoursehelper", ".local/share"),
    ("win32", "LOCALAPPDATA", "ShuCourseHelper", "AppData/Local"),
])
def test_database_location(platform, variable, folder, fallback, tmp_path, monkeypatch):
    monkeypatch.setattr(app, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(app, "APP_DIR", tmp_path / "shucoursehelper")
    monkeypatch.setenv(variable, "relative")
    assert app.default_database() == Path.home() / fallback / folder / app.DB_NAME
    monkeypatch.setenv(variable, str(tmp_path / "用户 资料"))
    assert app.default_database() == tmp_path / "用户 资料" / folder / app.DB_NAME

    legacy = tmp_path / "data" / app.DB_NAME
    legacy.parent.mkdir()
    legacy.touch()
    (tmp_path / "pyproject.toml").touch()
    assert app.default_database() == legacy


@pytest.mark.parametrize(("platform", "gui", "renderer", "module", "pane"), [
    ("linux", "gtk", "gtkwebkit2", "gtk_portal", "GtkPortalPane"),
    ("win32", "edgechromium", "edgechromium", "windows_portal", "WindowsPortalPane"),
])
def test_desktop_backend(platform, gui, renderer, module, pane, tmp_path, monkeypatch):
    monkeypatch.setattr(app, "sys", SimpleNamespace(platform=platform))
    constructor = Mock()
    webkit = SimpleNamespace(get_major_version=lambda: 2, get_minor_version=lambda: 40)
    backend = SimpleNamespace(WebKit2=webkit, **{pane: constructor})
    monkeypatch.setitem(sys.modules, f"shucoursehelper.{module}", backend)

    class Event:
        def __iadd__(self, callback):
            return callback

    window = Mock(events=SimpleNamespace(initialized=Event(), before_show=Event()))
    webview = SimpleNamespace(create_window=Mock(return_value=window), renderer=renderer)
    monkeypatch.setitem(sys.modules, "webview", webview)

    def start(**kwargs):
        assert kwargs == {"gui": gui, "debug": True}
        assert window.events.initialized(webview.renderer)
        window.events.before_show()

    webview.start = start
    database = tmp_path / "中文 目录" / "custom.db"
    app.launch_app(db_path=database, debug=True)
    profile = database.with_name("custom.db.portal")
    assert database.is_file() and profile.is_dir()
    constructor.assert_called_once_with(window.native, app.SHU_PORTAL_URL, profile)
    assert webview.create_window.call_args.kwargs["url"] == app.WEB_INDEX.as_uri()
    assert not window.events.initialized("mshtml")


def test_unsupported_platform(monkeypatch):
    monkeypatch.setattr(app, "sys", SimpleNamespace(platform="unsupported"))
    with pytest.raises(RuntimeError, match="暂不支持"):
        app._select_gui()


def test_webview2_old_navigation_cannot_redirect_current_page(monkeypatch):
    import importlib.util

    for name in ("System", "System.Windows", "System.Windows.Forms", "System.Threading.Tasks",
                 "Microsoft.Web.WebView2.WinForms"):
        monkeypatch.setitem(sys.modules, name, Mock())
    spec = importlib.util.spec_from_file_location(
        "shucoursehelper.windows_portal", app.APP_DIR / "windows_portal.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    pane = object.__new__(module.WindowsPortalPane)
    pane._status = SimpleNamespace(Text="")
    pane._handle_page_failure = Mock(return_value=False)
    pane._save_entry_url = Mock()
    core = SimpleNamespace(Source="https://jwxt.shu.edu.cn/")
    for n in (1, 2):
        pane._on_loading(core, SimpleNamespace(Uri=core.Source, NavigationId=n))
    pane._on_loaded(core, SimpleNamespace(NavigationId=1, IsSuccess=False,
                                         WebErrorStatus="Timeout", HttpStatusCode=0))
    pane._handle_page_failure.assert_not_called()
    assert pane._navigation_id == 2
    pane._on_process_failed(core, SimpleNamespace(ProcessFailedKind="RenderProcessExited"))
    assert "渲染进程已退出" in pane._status.Text
    pane._on_loaded(core, SimpleNamespace(NavigationId=2, IsSuccess=True,
                                         WebErrorStatus="Unknown", HttpStatusCode=200))
    assert pane._navigation_id is None and not pane._process_error
    pane._save_entry_url.assert_called_once_with(core.Source)
