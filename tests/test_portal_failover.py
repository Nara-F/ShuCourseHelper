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
    pane = OfflinePane([404, ""], [404, ""], [200, [{"jxb_id": "J"}]], [404, ""])
    api = HelperAPI(CourseStorage(tmp_path / "mode.db"), pane)
    with pytest.raises(RuntimeError, match="404"):
        api.bridge.fetch_selected_courses()
    assert pane.switches == 0
    api.set_mode("round2")
    assert api.bridge.fetch_selected_courses()[0]["jxb_id"] == "J"
    with pytest.raises(RuntimeError, match="404"):
        api.bridge.fetch_selected_courses()
    assert pane.switches == 1
    assert [c[0] for c in pane.calls] == ["jwxt.shu.edu.cn"] * 2 + ["byxk.shu.edu.cn"] * 2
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
    pane = OfflinePane(failure, [200, []])
    assert bridge(pane).fetch_selected_courses() == []
    assert pane.switches == 1 and len(pane.calls) == 2


@pytest.mark.parametrize("field", ["xh", "xkkz_id", "xkxqm", "xkxnm", "xklc"])
def test_mismatched_backup_never_replays(field):
    pane = OfflinePane([404, ""])
    pane.backup_fields[field] = "changed"
    with pytest.raises(PortalSwitchError, match="不一致"):
        bridge(pane).fetch_selected_courses()
    assert len(pane.calls) == 1


def test_inner_class_404_restarts_search_on_backup():
    page = [200, {"tmpList": [{"kch_id": "K"}]}]
    pane = OfflinePane(page, [404, ""], page, [200, [{"jxb_id": "J"}]])
    assert bridge(pane).search_courses("K")["classes"][0]["jxb_id"] == "J"
    assert pane.switches == 1 and len(pane.calls) == 4


def test_standalone_write_never_replayed():
    pane = OfflinePane([404, ""])
    with pytest.raises(PortalSwitchError, match="未确认"):
        bridge(pane).drop_course("K", "original")
    assert pane.switches == 1 and len(pane.calls) == 1


@pytest.mark.parametrize("already_applied", [True, False])
@pytest.mark.parametrize("failure", [404, 502, "TimeoutError"])
def test_grab_reconciles_before_resuming_on_backup(monkeypatch, already_applied, failure):
    monkeypatch.setattr(Round2GrabEngine, "_sleep_cancellable", lambda *args: None)
    page = [200, {"tmpList": [{"kch_id": "K", "kcmc": "课程"}]}]
    def classes(token):
        return [200, [{"jxb_id": "J", "do_jxb_id": token, "jxbrl": "12", "yxzrs": "5"}]]

    selected = [200, [{"jxb_id": "J", "do_jxb_id": "fresh", "kch_id": "K"}]]
    pane = OfflinePane(
        [200, []], page, classes("old"), [failure, "missing"],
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
