import os
import time
from concurrent.futures import Future

import pytest

from shucoursehelper import app


@pytest.mark.skipif(os.environ.get("SHU_DESKTOP_TEST") != "1", reason="requires a desktop session")
def test_native_portal(tmp_path, monkeypatch):
    """Exercise both real views offline, including calls while the portal is hidden."""
    import webview

    page = tmp_path / "测试教务.html"
    page.write_text('<meta charset="utf-8"><title>离线教务</title>', encoding="utf-8")
    monkeypatch.setattr(app, "SHU_PORTAL_URL", page.as_uri())
    api_class = app.HelperAPI
    start = webview.start
    outcome = Future()

    def capture_api(storage):
        nonlocal api
        api = api_class(storage)
        return api

    def exercise():
        window = webview.windows[0]
        try:
            assert window.events.loaded.wait(30), "workspace failed to load"
            assert window.evaluate_js("typeof window.pywebview.api.get_app_state") == "function"
            assert api.show_portal_window() == {"ok": True, "portal_visible": True}
            deadline = time.monotonic() + 25
            while (status := api.get_portal_status()).get("title") != "离线教务":
                assert time.monotonic() < deadline, status
                time.sleep(0.1)
            assert api.portal.evaluate_js("window.__SHU_HELPER_NAV_PATCHED__") is True
            assert api.portal.evaluate_js("typeof window.pywebview") == "undefined"
            assert api.hide_portal_window() == {"ok": True, "portal_visible": False}
            assert api.portal.evaluate_async_js(
                "await new Promise(r => setTimeout(r, 10)); window.marker = 42; return {title: document.title}", 5
            ) == {"title": "离线教务"}
            assert api.bridge._run_async_job("return {value: window.marker};") == {"value": 42}
            with pytest.raises(RuntimeError, match="模拟失败"):
                api.bridge._run_async_job("throw new Error('模拟失败');")
            assert api.show_portal_window()["ok"]
            assert api.portal.evaluate_js("window.marker") == 42
            assert api.reload_portal()["ok"]
            assert api.hide_portal_window()["ok"]
            outcome.set_result(True)
        except BaseException as exc:
            outcome.set_exception(exc)
        finally:
            window.destroy()

    api = None
    monkeypatch.setattr(app, "HelperAPI", capture_api)
    monkeypatch.setattr(webview, "start", lambda **kwargs: start(exercise, **kwargs))
    app.launch_app(tmp_path / "课表 测试.sqlite3")
    assert outcome.result(timeout=1)
