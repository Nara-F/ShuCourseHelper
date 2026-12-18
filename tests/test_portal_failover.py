"""Exercise real bridge scripts against two offline SHU documents. No network."""

import json
import shutil
import subprocess
from unittest.mock import Mock

import pytest

from shucoursehelper.api import HelperAPI
from shucoursehelper.models import CourseClass
from shucoursehelper.portal import PortalPane
from shucoursehelper.portal_failover import (
    BACKUP_LOGIN, COURSE_PATH, ORIGINS, PortalSwitchError, Round2Failover,
)
from shucoursehelper.round2_grabber import Round2GrabEngine
from shucoursehelper.shu_bridge import ShuPortalBridge
from shucoursehelper.storage import CourseStorage

_SCRIPT = r"""
const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const {script, fields, replies, calls, asyncJob} = input;
const location = new URL(input.url);
location.replace = url => {location.href = url};
const window = {};
const document = {
  readyState: 'complete',
  getElementById: id => id in fields ? {value:fields[id]} : null,
  querySelectorAll: selector => selector.startsWith('a,') ? [{
    textContent: ' 本研一体化选课 ', getAttribute: () => '',
    click: () => {location.href = location.origin + input.path + '?gnmkdm=N253512'}
  }] : []
};
const fetch = async (url, opts) => {
  const [status, data, redirected] = replies.shift() || [500, 'unexpected request'];
  const params = new URLSearchParams(opts.body);
  calls.push([location.hostname, url.split('?')[0].split('/').pop(), params.get('jxb_ids')]);
  if (typeof status === 'string') throw Object.assign(new Error('offline'), {name:status});
  return {ok:status === 200, status, redirected, url, json:async()=>data, clone(){return this},
          headers:{get: k => k==='Content-Type' && typeof data==='string'?'text/html':null},
          text:async()=>typeof data==='string'?data:JSON.stringify(data)};
};
(async()=>{
 const run = new (Object.getPrototypeOf(async function(){}).constructor)(
   'document','location','fetch','window',script);
 const value = asyncJob ? await run(document,location,fetch,window) : eval(script);
 process.stdout.write(JSON.stringify({value,replies,calls,url:location.href}));
})().catch(e=>{console.error(e);process.exitCode=1});
"""


class OfflinePane:
    visible = False

    def __init__(self, *replies):
        self.url = ORIGINS[0] + COURSE_PATH
        self.fields = dict(xkxnm="2026", xkxqm="16", xkkz_id="round2", xklc="2", xh="demo")
        self.backup_fields = self.fields.copy()
        self.replies = list(replies)
        self.calls = []
        self.switches = 0

    def open_backup(self):
        self.switches += 1
        # SHU's SSO can first land on the HTTP home page.
        self.url = "http://byxk.shu.edu.cn/jwglxt/xtgl/index_initMenu.html"
        self.fields = self.backup_fields

    def evaluate_js(self, script):
        return self._run(script, False)

    def evaluate_async_js(self, script, timeout_sec):
        return self._run(script, True)

    def _run(self, script, async_job):
        if not shutil.which("node"):
            pytest.skip("Node.js unavailable")
        data = dict(url=self.url, fields=self.fields, script=script, path=COURSE_PATH,
                    replies=self.replies, calls=self.calls, asyncJob=async_job)
        proc = subprocess.run(["node", "-e", _SCRIPT], input=json.dumps(data), capture_output=True,
                              encoding="utf-8", check=True, timeout=5)
        out = json.loads(proc.stdout)
        self.calls, self.url, self.replies = out["calls"], out["url"], out["replies"]
        return out.get("value")


def bridge(pane):
    return ShuPortalBridge(pane, failover=Round2Failover(pane, lambda: True))


def test_main_document_only_switches_for_known_primary_entries(tmp_path):
    pane = PortalPane(ORIGINS[0] + "/", tmp_path, lambda f: f())
    pane.open_backup = Mock()
    assert not pane._handle_page_failure(ORIGINS[0] + COURSE_PATH, 404)
    pane.backup_enabled = lambda: True
    for url in (BACKUP_LOGIN, ORIGINS[0] + ".example.org/", ORIGINS[0] + "/style.css"):
        assert not pane._handle_page_failure(url, 404)
    assert not pane._handle_page_failure(ORIGINS[0] + "/", 403)
    assert pane._handle_page_failure(ORIGINS[0] + COURSE_PATH + "?ticket=private", 404)
    pane.open_backup.assert_called_once_with()
    assert pane._handle_page_failure(ORIGINS[0] + "/", 503)
    assert pane._handle_page_failure(ORIGINS[0] + "/", 0, network_error=True)
    assert not pane._handle_page_failure(ORIGINS[0] + "/", 0)


def test_two_modes_and_single_read_replay(tmp_path):
    pane = OfflinePane([404, ""], [404, ""], [503, ""], [200, [{"jxb_id": "J"}]], [404, ""])
    api = HelperAPI(CourseStorage(tmp_path / "mode.db"), pane)
    with pytest.raises(RuntimeError, match="404"):
        api.bridge.fetch_selected_courses()
    assert pane.switches == 0
    api.set_mode("round2")
    assert api.bridge.fetch_selected_courses()[0]["jxb_id"] == "J"
    with pytest.raises(RuntimeError, match="404"):
        api.bridge.fetch_selected_courses()
    assert pane.switches == 1
    assert [c[0] for c in pane.calls] == ["jwxt.shu.edu.cn"] * 3 + ["byxk.shu.edu.cn"] * 2
    assert api.get_portal_status()["ready"]
    pane.fields["xkkz_id"] = ""
    assert not api.get_portal_status()["ready"]


@pytest.mark.parametrize("response", [
    [401, ""], [403, ""], [429, ""], [503, "验证码"], [404, "", True],
    [200, "<html>统一身份认证</html>"], [200, {"msg": "HTTP 404"}],
    [200, "<html>503 请求频繁</html>"], [200, "<html>尚未开放</html>"],
])
def test_no_switch_on_other_errors(response):
    pane = OfflinePane(response)
    with pytest.raises(RuntimeError):
        bridge(pane).fetch_selected_courses()
    assert not pane.switches


@pytest.mark.parametrize("failure", [
    [408, ""], [500, ""], [502, ""], [503, ""], [504, ""],
    ["TimeoutError", ""], ["TypeError", ""], ["NetworkError", ""],
    [200, "<html>404 Not Found</html>"], [200, "<html>系统维护中</html>"],
])
def test_service_outages_switch_once(failure):
    pane = OfflinePane(failure, [503, ""], [200, []])
    assert bridge(pane).fetch_selected_courses() == []
    assert pane.switches == 1 and len(pane.calls) == 3


@pytest.mark.parametrize("field", ["xh", "xkkz_id", "xkxqm", "xkxnm", "xklc"])
def test_mismatched_backup_never_replays(field):
    pane = OfflinePane([404, ""], [503, ""])
    pane.backup_fields[field] = "changed"
    with pytest.raises(PortalSwitchError, match="不一致"):
        bridge(pane).fetch_selected_courses()
    assert len(pane.calls) == 2


def test_inner_class_404_restarts_search_on_backup():
    page = [200, {"tmpList": [{"kch_id": "K"}]}]
    pane = OfflinePane(page, [404, ""], [503, ""], page, [200, [{"jxb_id": "J"}]])
    assert bridge(pane).search_courses("K")["classes"][0]["jxb_id"] == "J"
    assert pane.switches == 1 and len(pane.calls) == 5


def test_standalone_write_never_replayed():
    pane = OfflinePane([404, ""], [503, ""])
    with pytest.raises(PortalSwitchError, match="未确认"):
        bridge(pane).drop_course("K", "original")
    assert pane.switches == 1 and len(pane.calls) == 2
    assert [c[2] for c in pane.calls] == ["original", None]


@pytest.mark.parametrize("already_applied", [True, False])
@pytest.mark.parametrize("failure", [404, 502, "TimeoutError"])
def test_grab_reconciles_before_resuming_on_backup(monkeypatch, already_applied, failure):
    monkeypatch.setattr(Round2GrabEngine, "_sleep_cancellable", lambda *args: None)
    page = [200, {"tmpList": [{"kch_id": "K", "kcmc": "课程"}]}]
    def classes(token):
        return [200, [{"jxb_id": "J", "do_jxb_id": token, "jxbrl": "12", "yxzrs": "5"}]]

    selected = [200, [{"jxb_id": "J", "do_jxb_id": "fresh", "kch_id": "K"}]]
    pane = OfflinePane(
        [200, []], page, classes("old"), [failure, "missing"], [503, ""],
        *([selected] if already_applied else [[200, []], page, classes("fresh"), [200, {"flag": "1"}]]),
        selected,
    )
    transport = bridge(pane)
    course = CourseClass(jxb_id="J", kch_id="K", kcmc="课程", jxbmc="班")
    engine = Round2GrabEngine(get_bridge=lambda: transport, resolve_targets=lambda _: [course],
                              on_complete=lambda _: None)
    result = engine.start(jxb_ids=["J"], target_epoch=None, background=False)["status"]
    assert result["status"] == "completed", result
    assert result["summary"]["ok"] and result["http_404_count"] == int(failure == 404)
    assert pane.switches == 1 and not pane.replies
    assert "ChoosedDisplay" in pane.calls[4][1]
    assert [token for _, _, token in pane.calls if token] == (
        ["old"] if already_applied else ["old", "fresh"]
    )


def _engine_for(pane):
    transport = bridge(pane)
    course = CourseClass(jxb_id="J", kch_id="K", kcmc="课程", jxbmc="班")
    return Round2GrabEngine(get_bridge=lambda: transport, resolve_targets=lambda _: [course],
                            on_complete=lambda _: None)


def test_slow_sso_outlives_request_budget(monkeypatch):
    import time
    from shucoursehelper import portal_failover

    # Let the redirect outlive both the request and the old 12s cap.
    clock = Mock()
    clock.monotonic.side_effect = lambda: time.monotonic() + (15 if pane.switches else 0)
    monkeypatch.setattr(portal_failover, "time", clock)
    selected = [200, [{"jxb_id": "J", "do_jxb_id": "fresh", "kch_id": "K"}]]
    pane = OfflinePane([200, []], [200, {"tmpList": [{"kch_id": "K"}]}],
                       [200, [{"jxb_id": "J", "do_jxb_id": "old"}]], selected, selected)
    pane.replies[3:3] = [[503, "busy"], [503, "busy"]]
    state = _engine_for(pane).start(jxb_ids=["J"], target_epoch=None, background=False)["status"]
    assert state["status"] == "completed", state
    assert pane.switches == 1 and not pane.replies
    assert not state["waiting_for_backup"]
    assert portal_failover.grab_recovery.get() is None


def test_webview_timeout_reconciles_on_same_page_without_replaying_write():
    selected = [200, [{"jxb_id": "J", "do_jxb_id": "old", "kch_id": "K"}]]
    pane = OfflinePane([200, []], [200, {"tmpList": [{"kch_id": "K"}]}],
                       [200, [{"jxb_id": "J", "do_jxb_id": "old"}]], selected, selected)
    evaluate = pane.evaluate_async_js
    attempts = []

    def timeout_on_write(script, timeout):
        if "xkBcZyZzxkYzb" in script:
            attempts.append(pane.url)
            raise TimeoutError("WebView2")
        return evaluate(script, timeout)

    pane.evaluate_async_js = timeout_on_write
    state = _engine_for(pane).start(jxb_ids=["J"], target_epoch=None, background=False)["status"]
    assert state["status"] == "completed", state
    assert attempts == [ORIGINS[0] + COURSE_PATH]
    assert pane.switches == 0 and not pane.replies
    assert state["summary"]["ok"]


def test_verified_grab_keeps_portal_ready_for_next_preview(tmp_path):
    pane = OfflinePane([200, []], [200, []], [200, []])
    pane.reload = Mock(side_effect=lambda: pane.fields.clear())
    api = HelperAPI(CourseStorage(tmp_path / "session.db"), pane)
    api.set_mode("round2")
    api._sync_enrolled_after_grab([])
    pane.reload.assert_not_called()
    assert api.get_portal_status()["ready"]
    assert api.bridge.fetch_selected_courses() == []


def test_cancel_during_backup_login_stops_without_submission():
    import threading

    pane = OfflinePane([503, ""], [503, ""])
    navigating = threading.Event()

    def login():
        pane.url = BACKUP_LOGIN
        navigating.set()

    pane.open_backup = login
    engine = _engine_for(pane)
    engine.start(jxb_ids=["J"], target_epoch=None)
    assert navigating.wait(5)
    assert engine.get_status()["waiting_for_backup"]
    engine.cancel()
    assert engine.get_status()["status"] == "cancelled"
    assert len(pane.calls) == 2 and not pane.calls[0][2]


def test_backup_wait_cannot_exceed_task_deadline(monkeypatch):
    import time
    from shucoursehelper import portal_failover

    pane = OfflinePane([503, ""], [503, ""])
    clock = Mock()
    clock.monotonic.side_effect = lambda: time.monotonic() + (20 if pane.switches else 0)
    monkeypatch.setattr(portal_failover, "time", clock)
    state = _engine_for(pane).start(jxb_ids=["J"], target_epoch=None, max_duration_sec=15,
                                    background=False)["status"]
    assert state["status"] == "failed" and "备链未就绪" in state["error"]
    assert len(pane.calls) == 2 and not state["waiting_for_backup"]


def test_primary_roster_recovers_after_transient_failure():
    pane = OfflinePane(["TimeoutError", ""], [200, [{"jxb_id": "J"}]])
    assert bridge(pane).fetch_selected_courses()[0]["jxb_id"] == "J"
    assert pane.switches == 0


def test_grab_single_timeout_keeps_healthy_primary(monkeypatch):
    monkeypatch.setattr(Round2GrabEngine, "_sleep_cancellable", lambda *args: None)
    selected = [200, [{"jxb_id": "J", "do_jxb_id": "old", "kch_id": "K"}]]
    pane = OfflinePane([200, []], [200, {"tmpList": [{"kch_id": "K"}]}],
                       [200, [{"jxb_id": "J", "do_jxb_id": "old"}]],
                       ["TimeoutError", ""], selected, selected)
    state = _engine_for(pane).start(jxb_ids=["J"], target_epoch=None, background=False)["status"]
    assert state["summary"]["ok"], state
    assert pane.switches == 0 and not pane.replies
    assert [c[2] for c in pane.calls if c[2]] == ["old"]


def test_clock_probe_cannot_redirect_the_portal():
    pane = OfflinePane([503, ""])
    assert not bridge(pane).probe_portal_clock()["ok"]
    assert pane.switches == 0


def test_reentering_primary_after_failed_switch_resets_route():
    pane = OfflinePane([404, ""], [503, ""], [200, []])
    pane.backup_fields["xh"] = "changed"
    transport = bridge(pane)
    original = pane.fields
    with pytest.raises(PortalSwitchError, match="不一致"):
        transport.fetch_selected_courses()
    pane.url, pane.fields = ORIGINS[0] + COURSE_PATH, original
    assert transport.fetch_selected_courses() == []
    assert transport.backup_generation == 0
    with pytest.raises(PortalSwitchError, match="重新核对"):
        transport.execute_round2_grab_wave(drops=[], enrolls=[], expected_generation=1)


def test_protected_confirmation_cannot_trigger_switch():
    pane = OfflinePane([503, ""], [429, ""])
    with pytest.raises(RuntimeError):
        bridge(pane).fetch_selected_courses()
    assert not pane.switches


@pytest.mark.parametrize("transient", [False, True])
def test_grab_after_failed_switch_prewarms_on_primary_and_submits_once(transient):
    kept = [dict(kch_id=f"K{i}", jxb_id=f"J{i}", kcmc="原课", jxbmc="原班") for i in range(12)]
    pane = OfflinePane([503, ""], [503, ""])
    transport = bridge(pane)
    original = pane.fields
    pane.backup_fields["xh"] = "other"
    with pytest.raises(PortalSwitchError, match="不一致"):
        transport.fetch_selected_courses()

    pane.url, pane.fields = ORIGINS[0] + COURSE_PATH, original
    pane.replies = [
        *([[503, ""]] if transient else []),
        [200, kept], [200, {"tmpList": [{"kch_id": "K"}]}],
        [200, [{"jxb_id": "J", "do_jxb_id": "fresh"}]],
        [200, {"flag": "1"}], [200, kept + [{"jxb_id": "J", "kch_id": "K"}]],
    ]
    targets = [CourseClass.from_dict(row) for row in kept]
    targets.append(CourseClass(jxb_id="J", kch_id="K", kcmc="新课", jxbmc="新班"))
    engine = Round2GrabEngine(get_bridge=lambda: transport, resolve_targets=lambda _: targets,
                              on_complete=lambda _: None)
    state = engine.start(jxb_ids=[r.jxb_id for r in targets], target_epoch=None, background=False)["status"]
    assert state["summary"]["ok"] and state["summary"]["kept_total"] == 12
    assert state["wave_count"] == state["total_requests"] == 1
    assert [c[2] for c in pane.calls if c[2]] == ["fresh"]
    assert transport.backup_generation == 0 and pane.switches == 1 and not pane.replies


def test_primary_restore_rejects_changed_account():
    pane = OfflinePane([503, ""], [503, ""], [200, []])
    transport = bridge(pane)
    pane.backup_fields["xh"] = "other"
    with pytest.raises(PortalSwitchError, match="不一致"):
        transport.fetch_selected_courses()
    pane.url = ORIGINS[0] + COURSE_PATH
    with pytest.raises(PortalSwitchError, match="主站账号"):
        transport.fetch_selected_courses()
    assert transport.backup_generation != 0


@pytest.mark.parametrize(("response", "expired"), [
    ([401, ""], True),
    ([200, '<html><form id="loginForm"></form></html>'], True),
    ([403, "Forbidden"], False),
    ([429, ""], False),
    ([200, "<html>系统繁忙</html>"], False),
    ([200, [], True], False),
    (["TimeoutError", ""], False),
])
def test_session_check_distinguishes_login_from_unavailable(response, expired):
    pane = OfflinePane(response)
    result = bridge(pane).probe_portal_clock()
    assert not result["ok"] and result["error"]
    assert bool(result.get("auth_expired")) == expired
    assert not pane.switches and len(pane.calls) == 1
    assert "ChoosedDisplay" in pane.calls[0][1]


def test_background_check_returns_no_roster_or_session_fields():
    pane = OfflinePane([200, [{"jxb_id": "private", "kch_id": "K"}]])
    result = bridge(pane).probe_portal_clock()
    assert result["ok"]
    assert set(result) == {"ok", "status", "rtt_ms", "server_date", "hidden", "offset_ms"}


def test_expired_session_at_prewarm_cannot_submit():
    pane = OfflinePane([401, ""])
    state = _engine_for(pane).start(jxb_ids=["J"], target_epoch=None, background=False)["status"]
    assert state["status"] == "failed" and "重新登录" in state["error"]
    assert not pane.switches and state["wave_count"] == 0 and len(pane.calls) == 1
