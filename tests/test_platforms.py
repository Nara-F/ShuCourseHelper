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
