import json
import shutil
import subprocess
import time
from pathlib import Path
from unittest.mock import Mock

import pytest

from shucoursehelper.api import HelperAPI
from shucoursehelper.models import Breakdown, CourseClass
from shucoursehelper.recommender import ArrangementStrategy, generate_arrangements
from shucoursehelper.round2_grabber import Round2GrabEngine, build_round2_grab_plan
from shucoursehelper.shu_bridge import ShuPortalBridge
from shucoursehelper.storage import CourseStorage


@pytest.fixture
def node():
    binary = shutil.which("node")
    if not binary:
        pytest.skip("Node.js required to exercise generated portal JavaScript")
    return binary


def _course(
    jxb_id: str,
    kch_id: str,
    schedule: str,
    *,
    desire: str = "normal",
    credits: float = 3.0,
    capacity: int = 100,
    ref_enrolled: int = 50,
    is_enrolled: bool = False,
    source: str = "live_search",
) -> CourseClass:
    return CourseClass(
        jxb_id=jxb_id,
        do_jxb_id=f"DO_{jxb_id}",
        kch_id=kch_id,
        kcmc=f"课程_{kch_id}",
        jxbmc=f"课程_{kch_id}-{jxb_id}",
        credits=credits,
        schedule_text=schedule,
        desire=desire,
        capacity=capacity,
        ref_enrolled=ref_enrolled,
        is_enrolled=is_enrolled,
        source=source,
    )


def test_round2_import_selected_allows_full_and_blocks_full_candidates(tmp_path: Path):
    storage = CourseStorage(tmp_path / "r2_import.sqlite3")
    api = HelperAPI(storage=storage)
    # Seed a Round 1 course to confirm Round 2 operations never leak into Round 1
    api.import_courses(
        [
            {
                "jxb_id": "R1_ONLY",
                "kch_id": "K_R1",
                "kcmc": "一轮专属课",
                "jxbmc": "一轮专属课-01",
                "schedule_text": "星期五第1-2节{1-16周}",
                "capacity": 50,
                "ref_enrolled": 65,
                "source": "live_search",
            }
        ]
    )
    api.set_mode("round2")
    assert api.get_app_state()["courses"] == []

    # Pre-existing Round 2 course with MUST desire should preserve desire on selected sync
    storage.upsert_course(
        _course("J_SEL_FULL", "K_SEL", "星期一第1-2节{1-16周}", desire="must", capacity=60, ref_enrolled=72),
        round_mode="round2",
    )

    bridge = Mock()
    bridge.fetch_selected_courses.return_value = [
        {
            "jxb_id": "J_SEL_FULL",
            "do_jxb_id": "DO_SEL_FULL",
            "kch_id": "K_SEL",
            "kcmc": "已选满员课",
            "jxbmc": "已选满员课-01",
            "schedule_text": "星期一第1-2节{1-16周}",
            "capacity": 60,
            "ref_enrolled": 75,
            "is_preset": True,
        }
    ]
    api.bridge = bridge

    synced = api.import_selected_courses()
    assert synced["ok"] is True
    assert synced["imported"] == 1
    [sel_course] = synced["state"]["courses"]
    assert sel_course["is_enrolled"] is True
    assert sel_course["desire"] == "must"
    # Imported already-selected courses default to not over-capacity / not full
    assert sel_course["ref_enrolled"] == 60
    assert sel_course["current_enrolled"] == 60
    assert sel_course["remaining_seats"] == 0
    assert sel_course["is_full"] is False
    assert sel_course["breakdown"] is None
    assert synced["state"]["round2_selected_count"] == 1
    assert synced["state"]["round2_selected_synced_at"] != ""
    # Already-enrolled course IS included in Round 2 arrangements!
    assert len(synced["state"]["arrangements"]) == 1
    assert synced["state"]["arrangements"][0]["jxb_ids"] == ["J_SEL_FULL"]

    # Importing a non-enrolled FULL candidate must be rejected in Round 2
    rejected = api.import_courses(
        [
            {
                "jxb_id": "J_FULL_CAND",
                "kch_id": "K_FULL",
                "kcmc": "已满候选",
                "jxbmc": "已满候选-01",
                "schedule_text": "星期二第3-4节{1-16周}",
                "capacity": 80,
                "ref_enrolled": 80,
                "source": "live_search",
            }
        ]
    )
    assert rejected["ok"] is False
    assert rejected["imported"] == 0
    assert rejected["skipped_full"] == 1

    # Mixed import: non-full imported, full skipped
    mixed = api.import_courses(
        [
            {
                "jxb_id": "J_FULL_CAND",
                "kch_id": "K_FULL",
                "kcmc": "已满候选",
                "schedule_text": "星期二第3-4节{1-16周}",
                "capacity": 80,
                "ref_enrolled": 80,
                "source": "live_search",
            },
            {
                "jxb_id": "J_OPEN_CAND",
                "kch_id": "K_OPEN",
                "kcmc": "未满候选",
                "schedule_text": "星期三第5-6节{1-16周}",
                "capacity": 80,
                "ref_enrolled": 75,
                "source": "live_search",
            },
        ]
    )
    assert mixed["ok"] is True
    assert mixed["imported"] == 1
    assert mixed["skipped_full"] == 1
    ids = {c["jxb_id"] for c in mixed["state"]["courses"]}
    assert ids == {"J_SEL_FULL", "J_OPEN_CAND"}

    # Switching back to Round 1 shows only the Round 1 pool untouched
    r1_state = api.set_mode("round1")
    assert [c["jxb_id"] for c in r1_state["courses"]] == ["R1_ONLY"]
    assert r1_state["courses"][0]["ref_enrolled"] == 65


def test_round2_recommender_orders_by_course_count_descending_without_probability():
    # M1 (MUST, 1-4节) conflicts with O1 (OPTIONAL, 1-2节) and O2 (OPTIONAL, 3-4节).
    # In Round 1 BALANCED, M1 (1 course, 1 MUST) wins;
    # In Round 2 COURSE_COUNT, {O1, O2} (2 courses) MUST rank #1 because ranking is by course count descending!
    m1 = _course("M1", "KM", "星期一第1-4节{1-16周}", desire="must", capacity=100, ref_enrolled=90)
    o1 = _course("O1", "KO1", "星期一第1-2节{1-16周}", desire="optional", capacity=100, ref_enrolled=99)
    o2 = _course("O2", "KO2", "星期一第3-4节{1-16周}", desire="optional", capacity=100, ref_enrolled=99)

    arrs = generate_arrangements([m1, o1, o2], strategy=ArrangementStrategy.COURSE_COUNT)
    assert len(arrs) == 2
    assert arrs[0].total_count == 2
    assert set(it.course.jxb_id for it in arrs[0].items) == {"O1", "O2"}
    assert arrs[0].joint_probability == 1.0
    assert arrs[0].has_unfetched is False
    assert arrs[1].total_count == 1
    assert [it.course.jxb_id for it in arrs[1].items] == ["M1"]


def test_round2_search_hide_full_scans_past_full_courses(tmp_path: Path, node: str):
    from tests.test_live_search import _FixturePortal, _section

    classes = {
        f"FULL_{i}": [_section(f"JF_{i}", "星期一第3-4节{1-16周}", jxbrl="50", yxzrs="50")]
        for i in range(1, 10)
    }
    classes["OPEN_COURSE"] = [
        _section("J_FULL_SEC", "星期二第3-4节{1-16周}", jxbrl="60", yxzrs="65"),
        _section("J_OPEN_SEC", "星期二第5-6节{1-16周}", jxbrl="60", yxzrs="58"),
    ]
    portal = _FixturePortal(node, classes)
    portal.visible = False
    api = HelperAPI(CourseStorage(tmp_path / "r2_search.sqlite3"), portal)
    api.set_mode("round2")
    api.bridge.fetch_breakdown = Mock()

    res = api.search_live_courses("", fetch_breakdowns=True, schedule_filter={"hide_full": True})
    assert res["ok"], res
    assert [c["jxb_id"] for c in res["candidates"]] == ["J_OPEN_SEC"]
    assert res["candidates"][0]["remaining_seats"] == 2
    # Round 2 must NOT call probability breakdown fetching
    api.bridge.fetch_breakdown.assert_not_called()


def test_round2_refresh_seats_clears_stale_round1_breakdown(tmp_path: Path):
    storage = CourseStorage(tmp_path / "r2_seats.sqlite3")
    storage.upsert_course(
        CourseClass(
            jxb_id="J1",
            kch_id="K1",
            kcmc="测试课",
            jxbmc="测试课-01",
            schedule_text="星期二第3-4节{1-16周}",
            capacity=100,
            ref_enrolled=120,
            breakdown=Breakdown(plan_count=120, total_real=120),
            source="live_search",
        ),
        round_mode="round2",
    )
    api = HelperAPI(storage)
    api.set_mode("round2")
    # Initially skipped because stale Round 1 breakdown says 120/100 (full)
    assert api.get_app_state()["arrangements"] == []

    bridge = Mock()
    bridge.fetch_selected_courses.return_value = []
    bridge.fetch_course_classes_by_code.return_value = {
        "J1": {"jxb_id": "J1", "do_jxb_id": "DO_FRESH", "capacity": 100, "ref_enrolled": 92, "xkkz_id": "R2_XK"}
    }
    api.bridge = bridge

    refreshed = api.refresh_round2_seats(delay_ms=150)
    assert refreshed["ok"] is True
    assert refreshed["updated"] == 1
    [c] = refreshed["state"]["courses"]
    assert c["breakdown"] is None
    assert c["ref_enrolled"] == 92
    assert c["remaining_seats"] == 8
    assert c["is_full"] is False
    assert len(refreshed["state"]["arrangements"]) == 1


def test_webview_grab_wave_chains_dependent_enroll_and_classifies_404_and_html(node: str):
    wave_harness = r"""
    const fixture = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
    const fields = { xkxnm: '2026', xkxqm: '1', xkkz_id: 'DOM_R2_XKKZ', kklxdm: '01', rwlx: '1', rlkz: '1' };
    const document = { getElementById: (id) => ({ value: fields[id] || '' }) };
    const location = { search: '?gnmkdm=N253512' };
    const calls = [];
    const performance = { now: () => clock };
    let clock = 0;

    const fetch = async (url, options) => {
      const params = new URLSearchParams(options.body);
      const isDrop = url.includes('tuikBc');
      const jxb = params.get('jxb_ids');
      calls.push([isDrop ? 'drop' : 'enroll', jxb, params.get('xkkz_id')]);
      const spec = fixture.responses[jxb];
      if (!spec) throw new Error('Unexpected jxb ' + jxb);
      if (spec.throwTimeout) {
        const err = new Error('aborted');
        err.name = 'AbortError';
        throw err;
      }
      return {
        ok: spec.status >= 200 && spec.status < 300,
        status: spec.status,
        redirected: Boolean(spec.redirected),
        url: spec.url || url,
        headers: { get: (h) => (h.toLowerCase() === 'date' ? 'Sun, 06 Dec 2026 05:00:00 GMT' : '') },
        text: async () => spec.body,
      };
    };

    const setTimeout = (fn, _ms) => {
      clock += 5;
      return 1;
    };
    const clearTimeout = () => {};
    const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
    const run = new AsyncFunction('document', 'location', 'fetch', 'setTimeout', 'clearTimeout', 'performance', fixture.script);
    run(document, location, fetch, setTimeout, clearTimeout, performance).then((result) => {
      process.stdout.write(JSON.stringify({ result, calls }));
    }).catch((err) => {
      console.error(err);
      process.exitCode = 1;
    });
    """

    class _WavePortal:
        def __init__(self, responses):
            self.responses = responses
            self.calls = []

        def evaluate_async_js(self, script, timeout_sec):
            completed = subprocess.run(
                [node, "-e", wave_harness],
                input=json.dumps({"script": script, "responses": self.responses}),
                capture_output=True,
                encoding="utf-8",
                check=True,
                timeout=min(timeout_sec, 5),
            )
            out = json.loads(completed.stdout)
            self.calls.extend(out["calls"])
            return out["result"]

    portal = _WavePortal(
        {
            "DO_D_OK": {"status": 200, "body": "1"},
            "DO_D_404": {"status": 404, "body": "<html>404 Not Found</html>"},
            "DO_E_CHAIN": {"status": 200, "body": json.dumps({"flag": "1", "msg": "选课成功"})},
            "DO_E_HTML": {"status": 200, "body": "<html><body>系统繁忙请排队</body></html>"},
            "DO_E_TIMEOUT": {"status": 200, "body": "", "throwTimeout": True},
            "DO_E_FULL": {"status": 200, "body": json.dumps({"flag": "-1", "msg": "人数已满"})},
        }
    )
    bridge = ShuPortalBridge(portal)

    res = bridge.execute_round2_grab_wave(
        drops=[
            {"jxb_id": "D_OK", "do_jxb_id": "DO_D_OK", "kch_id": "K1"},
            {"jxb_id": "D_404", "do_jxb_id": "DO_D_404", "kch_id": "K2"},
        ],
        enrolls=[
            {"jxb_id": "E_CHAIN", "do_jxb_id": "DO_E_CHAIN", "kch_id": "K1", "kcmc": "课1", "blocked_by": ["D_OK"]},
            {"jxb_id": "E_WAIT", "do_jxb_id": "DO_E_WAIT", "kch_id": "K2", "kcmc": "课2", "blocked_by": ["D_404"]},
            {"jxb_id": "E_HTML", "do_jxb_id": "DO_E_HTML", "kch_id": "K3", "kcmc": "课3", "blocked_by": []},
            {"jxb_id": "E_TIMEOUT", "do_jxb_id": "DO_E_TIMEOUT", "kch_id": "K4", "kcmc": "课4", "blocked_by": []},
            {"jxb_id": "E_FULL", "do_jxb_id": "DO_E_FULL", "kch_id": "K5", "kcmc": "课5", "blocked_by": []},
        ],
        request_timeout_ms=3000,
        stagger_ms=0,
        max_concurrency=4,
    )

    drops_by_id = {r["jxb_id"]: r for r in res["drop_results"]}
    enrolls_by_id = {r["jxb_id"]: r for r in res["enroll_results"]}

    assert drops_by_id["D_OK"]["ok"] is True
    assert drops_by_id["D_404"]["is_404"] is True
    assert drops_by_id["D_404"]["retryable"] is True
    # E_CHAIN must have chained immediately after D_OK inside the SAME wave!
    assert enrolls_by_id["E_CHAIN"]["ok"] is True
    # E_WAIT must NOT have fired because D_404 failed!
    assert enrolls_by_id["E_WAIT"]["skipped_waiting_drop"] is True
    # HTML busy page & AbortError timeout must be classified as retryable congestion
    assert enrolls_by_id["E_HTML"]["congestion"] is True and enrolls_by_id["E_HTML"]["retryable"] is True
    assert enrolls_by_id["E_TIMEOUT"]["timed_out"] is True and enrolls_by_id["E_TIMEOUT"]["retryable"] is True
    # Full class must be non-retryable full
    assert enrolls_by_id["E_FULL"]["full"] is True and enrolls_by_id["E_FULL"]["retryable"] is False


def test_grab_engine_survives_prolonged_404_with_probe_mode_and_bursts_on_recovery(monkeypatch):
    monkeypatch.setattr("shucoursehelper.round2_grabber.time.sleep", lambda _: None)
    monkeypatch.setattr(Round2GrabEngine, "_sleep_cancellable", lambda self, t, s, d: None)

    c_keep = _course("J_KEEP", "K_KEEP", "星期四第1-2节{1-16周}", is_enrolled=True)
    c_new1 = _course("J_NEW1", "K_SWAP", "星期一第1-2节{1-16周}", desire="must")
    c_new2 = _course("J_NEW2", "K_FREE", "星期三第5-6节{1-16周}", desire="normal")

    wave_calls = []

    class _OutageBridge:
        def __init__(self):
            self.selected = [
                {"jxb_id": "J_KEEP", "do_jxb_id": "DO_KEEP", "kch_id": "K_KEEP", "jxbmc": "保留课-01", "schedule_text": "星期四第1-2节{1-16周}"},
                {"jxb_id": "J_OLD", "do_jxb_id": "DO_OLD", "kch_id": "K_SWAP", "jxbmc": "旧换班课-01", "schedule_text": "星期五第1-2节{1-16周}"},
                {"jxb_id": "J_UNNEEDED", "do_jxb_id": "DO_UNNEEDED", "kch_id": "K_EXTRA", "jxbmc": "不需要的课-01", "schedule_text": "星期五第7-8节{1-16周}"},
            ]
            self.wave_no = 0

        def fetch_selected_courses(self):
            return list(self.selected)

        def fetch_course_classes_by_code(self, kch_id):
            return {}

        def execute_round2_grab_wave(self, *, drops, enrolls, request_timeout_ms, stagger_ms, max_concurrency):
            self.wave_no += 1
            wave_calls.append((len(drops), len(enrolls), max_concurrency))
            # Waves 1..4: prolonged 404 storm!
            if self.wave_no <= 4:
                return {
                    "drop_results": [
                        {"jxb_id": d["jxb_id"], "ok": False, "retryable": True, "congestion": True, "is_404": True, "code": "404", "msg": "HTTP 404", "elapsed_ms": 30}
                        for d in drops
                    ],
                    "enroll_results": [
                        {"jxb_id": e["jxb_id"], "ok": False, "retryable": True, "congestion": True, "is_404": True, "flag": "404", "msg": "HTTP 404", "elapsed_ms": 30}
                        for e in enrolls
                        if not e.get("blocked_by")
                    ],
                }
            # Wave 5+: site recovers! Succeed all dispatched drops & enrolls.
            drop_results = []
            done_ids = set()
            for d in drops:
                done_ids.add(d["jxb_id"])
                self.selected = [s for s in self.selected if s["jxb_id"] != d["jxb_id"]]
                drop_results.append({"jxb_id": d["jxb_id"], "ok": True, "retryable": False, "code": "1", "msg": "退课成功", "elapsed_ms": 45})
            enroll_results = []
            for e in enrolls:
                if all(b in done_ids for b in (e.get("blocked_by") or [])):
                    self.selected.append({"jxb_id": e["jxb_id"], "kch_id": e["kch_id"]})
                    enroll_results.append({"jxb_id": e["jxb_id"], "ok": True, "retryable": False, "flag": "1", "msg": "选课成功", "elapsed_ms": 60})
                else:
                    enroll_results.append({"jxb_id": e["jxb_id"], "ok": False, "skipped_waiting_drop": True})
            return {"drop_results": drop_results, "enroll_results": enroll_results}

    bridge = _OutageBridge()
    completed_selected = []
    engine = Round2GrabEngine(
        get_bridge=lambda: bridge,
        resolve_targets=lambda ids: [c for c in (c_keep, c_new1, c_new2) if c.jxb_id in ids],
        on_complete=lambda sel: completed_selected.extend(sel),
    )

    res = engine.start(
        jxb_ids=["J_KEEP", "J_NEW1", "J_NEW2"],
        target_epoch=None,
        arrangement_rank=1,
        max_duration_sec=60,
        drop_unmatched=True,
        rollback_on_failure=True,
        background=False,
    )
    assert res["ok"] is True
    st = res["status"]
    assert st["status"] == "completed"
    assert st["summary"]["ok"] is True
    assert st["summary"]["drop_success"] == 2
    assert st["summary"]["enroll_success"] == 2
    assert st["summary"]["kept_total"] == 1
    assert st["http_404_count"] >= 4

    # Waves 1 & 2 send full batch (default safe concurrency=2); Waves 3 & 4 enter single-probe mode (1 drop, 0 enrolls, conc=1);
    # Wave 5 probe succeeds on J_OLD -> Wave 6 immediately bursts back to default concurrency for remaining drop & both enrolls!
    assert wave_calls[0] == (2, 2, 2)
    assert wave_calls[2] == (1, 0, 1)
    assert wave_calls[3] == (1, 0, 1)
    assert wave_calls[4] == (1, 0, 1)
    assert wave_calls[5][0] == 1 and wave_calls[5][1] == 2 and wave_calls[5][2] == 2
    assert {s["jxb_id"] for s in completed_selected} == {"J_KEEP", "J_NEW1", "J_NEW2"}


def test_grab_engine_reconciles_timeout_and_rolls_back_when_replacement_is_full(monkeypatch):
    monkeypatch.setattr("shucoursehelper.round2_grabber.time.sleep", lambda _: None)
    monkeypatch.setattr(Round2GrabEngine, "_sleep_cancellable", lambda self, t, s, d: None)

    c_new = _course("J_NEW_FULL", "K_SWAP", "星期一第1-2节{1-16周}", desire="must")
    c_new2 = _course("J_NEW_OK", "K_FREE", "星期三第3-4节{1-16周}", desire="normal")

    class _MixedBridge:
        def __init__(self):
            self.selected = [
                {"jxb_id": "J_OLD", "do_jxb_id": "DO_OLD", "kch_id": "K_SWAP", "jxbmc": "旧课-01", "schedule_text": "星期一第1-2节{1-16周}"},
            ]
            self.wave = 0
            self.rolled_back = []

        def fetch_selected_courses(self):
            return list(self.selected)

        def fetch_course_classes_by_code(self, _kch):
            return {}

        def execute_round2_grab_wave(self, *, drops, enrolls, **_kw):
            self.wave += 1
            if self.wave == 1:
                # Drop J_OLD actually succeeded server-side, but client timed out!
                # Meanwhile J_NEW_OK succeeded!
                self.selected = [{"jxb_id": "J_NEW_OK", "kch_id": "K_FREE"}]
                return {
                    "drop_results": [{"jxb_id": "J_OLD", "ok": False, "retryable": True, "congestion": True, "timed_out": True, "msg": "退课请求超时"}],
                    "enroll_results": [
                        {"jxb_id": "J_NEW_OK", "ok": True, "retryable": False, "flag": "1", "msg": "选课成功"},
                        {"jxb_id": "J_NEW_FULL", "ok": False, "skipped_waiting_drop": True},
                    ],
                }
            if self.wave == 2:
                # After reconciliation marks J_OLD done, J_NEW_FULL fires and returns FULL (-1)
                return {
                    "drop_results": [],
                    "enroll_results": [{"jxb_id": "J_NEW_FULL", "ok": False, "retryable": False, "full": True, "flag": "-1", "msg": "人数已满"}],
                }
            # Wave 3: automatic rollback re-enrolls J_OLD!
            for e in enrolls:
                self.rolled_back.append(e["jxb_id"])
                self.selected.append({"jxb_id": e["jxb_id"], "kch_id": e["kch_id"]})
            return {
                "drop_results": [],
                "enroll_results": [{"jxb_id": e["jxb_id"], "ok": True, "flag": "1", "msg": "选课成功"} for e in enrolls],
            }

    bridge = _MixedBridge()
    engine = Round2GrabEngine(
        get_bridge=lambda: bridge,
        resolve_targets=lambda ids: [c for c in (c_new, c_new2) if c.jxb_id in ids],
    )
    res = engine.start(
        jxb_ids=["J_NEW_FULL", "J_NEW_OK"],
        target_epoch=None,
        rollback_on_failure=True,
        background=False,
    )
    st = res["status"]
    assert st["status"] == "completed"
    assert st["summary"]["drop_success"] == 1
    assert st["summary"]["enroll_success"] == 1
    assert st["summary"]["enroll_full"] == 1
    assert st["summary"]["rollback_total"] == 1
    assert st["summary"]["rollback_success"] == 1
    assert bridge.rolled_back == ["J_OLD"]


def test_grab_engine_can_arm_and_cancel_before_target_time(tmp_path: Path):
    storage = CourseStorage(tmp_path / "cancel.sqlite3")
    storage.upsert_course(_course("J1", "K1", "星期一第1-2节{1-16周}"), round_mode="round2")
    api = HelperAPI(storage)
    bridge = Mock()
    bridge.fetch_selected_courses.return_value = []
    api.bridge = bridge

    future_iso = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() + 120))
    started = api.start_round2_grab(["J1"], target_time_iso=future_iso, arrangement_rank=1)
    assert started["ok"] is True
    assert started["status"]["status"] == "armed"
    assert started["status"]["remaining_ms"] > 60_000

    cancelled = api.cancel_round2_grab()
    assert cancelled["ok"] is True
    assert cancelled["status"]["status"] == "cancelled"
    bridge.execute_round2_grab_wave.assert_not_called()


def test_fetch_selected_courses_rejects_http200_error_object_instead_of_empty_list(node: str):
    harness = r"""
    const fixture = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
    const fields = { xkxnm: '2026', xkxqm: '1', xkkz_id: 'XK1' };
    const document = { getElementById: (id) => ({ value: fields[id] || '' }) };
    const location = { search: '?gnmkdm=N253512' };
    const fetch = async () => ({
      ok: true,
      status: 200,
      redirected: false,
      url: 'https://jwxt.shu.edu.cn/jwglxt/xsxk/zzxkyzb_cxZzxkYzbChoosedDisplay.html',
      text: async () => fixture.body,
    });
    const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
    const run = new AsyncFunction('document', 'location', 'fetch', fixture.script);
    run(document, location, fetch).then((result) => {
      process.stdout.write(JSON.stringify(result));
    }).catch((err) => {
      console.error(err);
      process.exitCode = 1;
    });
    """

    class _Portal:
        def __init__(self, body: str):
            self.body = body

        def evaluate_async_js(self, script, timeout_sec):
            completed = subprocess.run(
                [node, "-e", harness],
                input=json.dumps({"script": script, "body": self.body}),
                capture_output=True,
                encoding="utf-8",
                check=True,
                timeout=min(timeout_sec, 5),
            )
            return json.loads(completed.stdout)

    # HTTP 200 error object MUST raise, NOT silently become []
    with pytest.raises(RuntimeError, match="系统繁忙"):
        ShuPortalBridge(_Portal(json.dumps({"flag": "0", "msg": "系统繁忙"}))).fetch_selected_courses()

    # HTTP 200 HTML busy page MUST raise, NOT silently become []
    with pytest.raises(RuntimeError, match="非 JSON"):
        ShuPortalBridge(_Portal("<html><body>502 Bad Gateway</body></html>")).fetch_selected_courses()

    # Genuine empty JSON array [] is still valid empty selection
    assert ShuPortalBridge(_Portal("[]")).fetch_selected_courses() == []


def test_final_verification_reverts_false_drop_and_marks_unverified_on_query_failure(monkeypatch):
    monkeypatch.setattr("shucoursehelper.round2_grabber.time.sleep", lambda _: None)
    monkeypatch.setattr(Round2GrabEngine, "_sleep_cancellable", lambda self, t, s, d: None)

    c_new = _course("J_NEW", "K_NEW", "星期二第3-4节{1-16周}")

    # Case A: Drop reported ok=True in wave, but final authoritative table STILL contains J_OLD!
    class _StaleDropBridge:
        def fetch_selected_courses(self, **_kw):
            return [
                {"jxb_id": "J_OLD", "do_jxb_id": "DO_OLD", "kch_id": "K_OLD", "jxbmc": "旧课-01", "schedule_text": "星期一第1-2节{1-16周}"},
            ]

        def fetch_course_classes_by_code(self, _kch, **_kw):
            return {}

        def execute_round2_grab_wave(self, *, drops, enrolls, **_kw):
            return {
                "drop_results": [{"jxb_id": d["jxb_id"], "ok": True, "code": "1", "msg": "退课成功"} for d in drops],
                "enroll_results": [{"jxb_id": e["jxb_id"], "ok": True, "flag": "1", "msg": "选课成功"} for e in enrolls],
            }

    engine_a = Round2GrabEngine(
        get_bridge=lambda: _StaleDropBridge(),
        resolve_targets=lambda _ids: [c_new],
    )
    res_a = engine_a.start(jxb_ids=["J_NEW"], target_epoch=None, drop_unmatched=True, background=False)
    st_a = res_a["status"]
    assert st_a["summary"]["verified"] is True
    assert st_a["summary"]["ok"] is False
    assert st_a["drops"][0]["status"] == "failed_permanent"
    assert st_a["enrolls"][0]["status"] == "failed_permanent"

    # Case B: Drop timed out and final fetch_selected_courses raises -> MUST be marked unverified & ok=False
    on_complete_calls = []

    class _VerifyFailBridge:
        def __init__(self):
            self.selected_calls = 0

        def fetch_selected_courses(self, **_kw):
            self.selected_calls += 1
            if self.selected_calls == 1:
                return [{"jxb_id": "J_OLD", "do_jxb_id": "DO_OLD", "kch_id": "K_OLD", "jxbmc": "旧课-01", "schedule_text": "星期一第1-2节{1-16周}"}]
            raise RuntimeError("已选课表接口返回异常：系统繁忙")

        def fetch_course_classes_by_code(self, _kch, **_kw):
            return {}

        def execute_round2_grab_wave(self, *, drops, enrolls, **_kw):
            return {
                "drop_results": [{"jxb_id": d["jxb_id"], "ok": False, "retryable": True, "congestion": True, "timed_out": True, "msg": "超时"} for d in drops],
                "enroll_results": [{"jxb_id": e["jxb_id"], "ok": True, "flag": "1", "msg": "选课成功"} for e in enrolls],
            }

    # Short deadline so loop exits after 1 wave and enters final verification
    now_mono = [100.0]

    def fake_mono():
        now_mono[0] += 10.0
        return now_mono[0]

    monkeypatch.setattr("shucoursehelper.round2_grabber.time.monotonic", fake_mono)
    engine_b = Round2GrabEngine(
        get_bridge=lambda: _VerifyFailBridge(),
        resolve_targets=lambda _ids: [c_new],
        on_complete=lambda sel: on_complete_calls.append(sel),
    )
    res_b = engine_b.start(jxb_ids=["J_NEW"], target_epoch=None, max_duration_sec=15, drop_unmatched=True, background=False)
    st_b = res_b["status"]
    assert st_b["summary"]["verified"] is False
    assert st_b["summary"]["ok"] is False
    assert st_b["summary"]["unverified_count"] == 1
    assert st_b["drops"][0]["status"] == "unverified"
    assert on_complete_calls == []


def test_cancelled_task_during_keepalive_never_submits_or_corrupts_new_task(monkeypatch):
    import threading

    in_keepalive = threading.Event()
    release_keepalive = threading.Event()
    submitted_jxb_ids = []

    c1 = _course("J_OLD_PLAN", "K1", "星期一第1-2节{1-16周}")
    c2 = _course("J_NEW_PLAN", "K2", "星期二第3-4节{1-16周}")

    class _KeepaliveBridge:
        def probe_portal_clock(self):
            in_keepalive.set()
            release_keepalive.wait(timeout=3.0)
            return {"ok": True, "rtt_ms": 20, "offset_ms": 0}

        def fetch_selected_courses(self, **_kw):
            return []

        def fetch_course_classes_by_code(self, _kch, **_kw):
            return {}

        def execute_round2_grab_wave(self, *, drops, enrolls, **_kw):
            for e in enrolls:
                submitted_jxb_ids.append(e["jxb_id"])
            return {
                "drop_results": [],
                "enroll_results": [{"jxb_id": e["jxb_id"], "ok": True, "flag": "1", "msg": "选课成功"} for e in enrolls],
            }

    # Trigger keepalive immediately on first armed loop iteration
    mono_val = [0.0]

    def fast_keepalive_mono():
        mono_val[0] += 50.0
        return mono_val[0]

    monkeypatch.setattr("shucoursehelper.round2_grabber.time.monotonic", fast_keepalive_mono)
    bridge = _KeepaliveBridge()
    engine = Round2GrabEngine(
        get_bridge=lambda: bridge,
        resolve_targets=lambda ids: [c for c in (c1, c2) if c.jxb_id in ids],
    )

    # Start Task 1 armed far in the future so it enters keepalive
    r1 = engine.start(jxb_ids=["J_OLD_PLAN"], target_epoch=time.time() + 180, arrangement_rank=1, background=True)
    assert r1["ok"] is True
    assert in_keepalive.wait(timeout=2.0)

    # Cancel Task 1 while it is still blocked inside probe_portal_clock()
    c_res = engine.cancel()
    assert c_res["status"]["status"] == "cancelling"

    # Starting Task 2 while Task 1 has NOT exited yet MUST be rejected (no overlapping workers!)
    blocked = engine.start(jxb_ids=["J_NEW_PLAN"], target_epoch=None, arrangement_rank=2, background=False)
    assert blocked["ok"] is False
    assert "退出" in blocked["error"]

    # Release keepalive -> Task 1 exits cleanly as cancelled without EVER submitting J_OLD_PLAN
    release_keepalive.set()
    deadline = time.time() + 2.0
    while engine.get_status()["status"] != "cancelled" and time.time() < deadline:
        time.sleep(0.01)
    assert engine.get_status()["status"] == "cancelled"
    assert submitted_jxb_ids == []

    # Now Task 2 starts cleanly and executes ONLY J_NEW_PLAN
    monkeypatch.setattr("shucoursehelper.round2_grabber.time.monotonic", time.monotonic)
    r2 = engine.start(jxb_ids=["J_NEW_PLAN"], target_epoch=None, arrangement_rank=2, background=False)
    assert r2["ok"] is True
    assert r2["status"]["arrangement_rank"] == 2
    assert submitted_jxb_ids == ["J_NEW_PLAN"]


def test_prewarm_hard_deadline_never_delays_t0_and_propagates_wave_budget(monkeypatch):
    c1 = _course("J1", "K1", "星期一第1-2节{1-16周}")
    c2 = _course("J2", "K2", "星期二第3-4节{1-16周}")
    recorded_prewarm_timeouts = []
    recorded_wave_budgets = []

    class _SlowPrewarmBridge:
        def fetch_selected_courses(self, *, timeout_sec=20.0, request_timeout_sec=14.0):
            recorded_prewarm_timeouts.append(("selected", timeout_sec, request_timeout_sec))
            return []

        def fetch_course_classes_by_code(self, kch_id, *, timeout_sec=20.0, request_timeout_sec=14.0):
            recorded_prewarm_timeouts.append(("code:" + kch_id, timeout_sec, request_timeout_sec))
            raise TimeoutError("simulated timeout")

        def execute_round2_grab_wave(self, *, drops, enrolls, request_timeout_ms=5000, wave_budget_ms=0, **_kw):
            recorded_wave_budgets.append((request_timeout_ms, wave_budget_ms))
            return {
                "drop_results": [],
                "enroll_results": [{"jxb_id": e["jxb_id"], "ok": True, "flag": "1", "msg": "选课成功"} for e in enrolls],
            }

    # Schedule fire_at 2.5s from now -> prewarm_deadline is fire_at - 1.2s (~1.3s budget, NOT 20s!)
    engine = Round2GrabEngine(
        get_bridge=lambda: _SlowPrewarmBridge(),
        resolve_targets=lambda ids: [c for c in (c1, c2) if c.jxb_id in ids],
    )
    fire_epoch = time.time() + 2.5
    started = time.monotonic()
    res = engine.start(jxb_ids=["J1", "J2"], target_epoch=fire_epoch, max_duration_sec=15, background=False)
    elapsed = time.monotonic() - started

    assert res["ok"] is True
    # Prewarm calls (everything before the final verify fetch_selected_courses) MUST have tight <= 4.5s / <= 3.5s budgets!
    prewarm_calls = recorded_prewarm_timeouts[:-1]
    verify_call = recorded_prewarm_timeouts[-1]
    assert prewarm_calls and all(outer <= 4.5 and req <= 3.5 for _, outer, req in prewarm_calls)
    assert verify_call == ("selected", 6.0, 4.5)
    # Must NOT have been delayed past fire_epoch by slow prewarm
    assert elapsed < 4.5
    # Wave budget must be propagated (<= 15000ms) and summary must split grab vs verify timing
    assert recorded_wave_budgets and 0 < recorded_wave_budgets[0][1] <= 15000
    assert "grab_elapsed_ms" in res["status"]["summary"]
    assert "verify_elapsed_ms" in res["status"]["summary"]


def test_rate_limit_429_precedes_partial_success_honors_retry_after_and_ramps_concurrency(monkeypatch, node: str):
    slept = []
    monkeypatch.setattr(
        Round2GrabEngine,
        "_sleep_cancellable",
        lambda self, task, seconds, deadline: slept.append(seconds),
    )

    c1 = _course("J1", "K1", "星期一第1-2节{1-16周}")
    c2 = _course("J2", "K2", "星期二第1-2节{1-16周}")
    c3 = _course("J3", "K3", "星期三第1-2节{1-16周}")
    c4 = _course("J4", "K4", "星期四第1-2节{1-16周}")
    seen_concurrencies = []

    class _RateLimitBridge:
        def __init__(self):
            self.wave = 0
            self.selected = []

        def fetch_selected_courses(self, **_kw):
            return list(self.selected)

        def fetch_course_classes_by_code(self, _kch, **_kw):
            return {}

        def execute_round2_grab_wave(self, *, drops, enrolls, max_concurrency=4, **_kw):
            self.wave += 1
            seen_concurrencies.append(max_concurrency)
            if self.wave == 1:
                # J1 succeeds, J2 hits HTTP 429 with Retry-After: 10s!
                self.selected.append({"jxb_id": "J1", "kch_id": "K1"})
                return {
                    "drop_results": [],
                    "enroll_results": [
                        {"jxb_id": "J1", "ok": True, "flag": "1", "msg": "选课成功"},
                        {"jxb_id": "J2", "ok": False, "retryable": True, "congestion": True, "rate_limited": True, "retry_after_ms": 10000, "msg": "HTTP 429"},
                        {"jxb_id": "J3", "ok": False, "retryable": True, "congestion": True, "msg": "繁忙"},
                        {"jxb_id": "J4", "ok": False, "retryable": True, "congestion": True, "msg": "繁忙"},
                    ],
                }
            # Each clean wave succeeds 1 remaining item so we can verify gradual concurrency ramp: 1 -> 2 -> 3
            first = enrolls[0]
            self.selected.append({"jxb_id": first["jxb_id"], "kch_id": first["kch_id"]})
            results = [{"jxb_id": first["jxb_id"], "ok": True, "flag": "1", "msg": "选课成功"}]
            for rest in enrolls[1:]:
                results.append({"jxb_id": rest["jxb_id"], "ok": False, "retryable": True, "congestion": True, "msg": "繁忙"})
            return {"drop_results": [], "enroll_results": results}

    bridge = _RateLimitBridge()
    engine = Round2GrabEngine(
        get_bridge=lambda: bridge,
        resolve_targets=lambda ids: [c for c in (c1, c2, c3, c4) if c.jxb_id in ids],
    )
    res = engine.start(jxb_ids=["J1", "J2", "J3", "J4"], target_epoch=None, max_concurrency=4, background=False)
    assert res["status"]["summary"]["ok"] is True
    # Wave 1 had BOTH a success AND a 429 Retry-After:10 -> MUST sleep >= 10s, NOT 0.04s!
    assert slept[0] >= 10.0
    # Concurrency must start at 4, drop to 1 after 429, then ramp gradually 1 -> 2 -> 3
    assert seen_concurrencies == [4, 1, 2, 3]


def test_webview_priority_queue_retry_after_and_straggler_cutoff(node: str):
    # Test 1: Priority queue dispatches unblocked chained enroll BEFORE queued tail ops,
    # and parses Retry-After header on HTTP 429.
    priority_harness = r"""
    const fixture = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
    const fields = { xkxnm: '2026', xkxqm: '1', xkkz_id: 'XK' };
    const document = { getElementById: (id) => ({ value: fields[id] || '' }) };
    const location = { search: '?gnmkdm=N253512' };
    const dispatchOrder = [];
    const fetch = (url, options) => new Promise((resolve, reject) => {
      const params = new URLSearchParams(options.body);
      const jxb = params.get('jxb_ids');
      dispatchOrder.push(jxb);
      const spec = fixture.specs[jxb] || { delay: 30, status: 200, body: '{"flag":"1","msg":"ok"}' };
      const timer = setTimeout(() => {
        resolve({
          ok: spec.status >= 200 && spec.status < 300,
          status: spec.status,
          redirected: false,
          url,
          headers: { get: (h) => (h.toLowerCase() === 'retry-after' ? (spec.retryAfter || '') : '') },
          text: async () => spec.body,
        });
      }, spec.delay);
      if (options.signal) {
        options.signal.addEventListener('abort', () => {
          clearTimeout(timer);
          const e = new Error('aborted'); e.name = 'AbortError';
          reject(e);
        });
      }
    });
    const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
    const run = new AsyncFunction('document', 'location', 'fetch', fixture.script);
    run(document, location, fetch).then((result) => {
      process.stdout.write(JSON.stringify({ result, dispatchOrder }));
    }).catch((err) => {
      console.error(err);
      process.exitCode = 1;
    });
    """

    class _RealTimerPortal:
        def __init__(self, specs):
            self.specs = specs
            self.dispatch_order = []

        def evaluate_async_js(self, script, timeout_sec):
            completed = subprocess.run(
                [node, "-e", priority_harness],
                input=json.dumps({"script": script, "specs": self.specs}),
                capture_output=True,
                encoding="utf-8",
                check=True,
                timeout=min(timeout_sec, 6),
            )
            out = json.loads(completed.stdout)
            self.dispatch_order = out["dispatchOrder"]
            return out["result"]

    # 8 ops with concurrency 4: D1 finishes in 10ms, others take 60ms.
    # Unblocked E_CHAIN must jump ahead of queued E_TAIL_1..E_TAIL_3!
    p1 = _RealTimerPortal(
        {
            "D1": {"delay": 10, "status": 200, "body": "1"},
            "E_429": {"delay": 60, "status": 429, "retryAfter": "10", "body": "Too Many Requests"},
            "E_2": {"delay": 60, "status": 200, "body": '{"flag":"1","msg":"ok"}'},
            "E_3": {"delay": 60, "status": 200, "body": '{"flag":"1","msg":"ok"}'},
            "E_TAIL_1": {"delay": 20, "status": 200, "body": '{"flag":"1","msg":"ok"}'},
            "E_TAIL_2": {"delay": 20, "status": 200, "body": '{"flag":"1","msg":"ok"}'},
            "E_TAIL_3": {"delay": 20, "status": 200, "body": '{"flag":"1","msg":"ok"}'},
            "E_CHAIN": {"delay": 10, "status": 200, "body": '{"flag":"1","msg":"ok"}'},
        }
    )
    res1 = ShuPortalBridge(p1).execute_round2_grab_wave(
        drops=[{"jxb_id": "D1", "do_jxb_id": "D1", "kch_id": "K1"}],
        enrolls=[
            {"jxb_id": "E_429", "do_jxb_id": "E_429", "kch_id": "K2", "kcmc": "c2", "blocked_by": []},
            {"jxb_id": "E_2", "do_jxb_id": "E_2", "kch_id": "K3", "kcmc": "c3", "blocked_by": []},
            {"jxb_id": "E_3", "do_jxb_id": "E_3", "kch_id": "K4", "kcmc": "c4", "blocked_by": []},
            {"jxb_id": "E_TAIL_1", "do_jxb_id": "E_TAIL_1", "kch_id": "K5", "kcmc": "c5", "blocked_by": []},
            {"jxb_id": "E_TAIL_2", "do_jxb_id": "E_TAIL_2", "kch_id": "K6", "kcmc": "c6", "blocked_by": []},
            {"jxb_id": "E_TAIL_3", "do_jxb_id": "E_TAIL_3", "kch_id": "K7", "kcmc": "c7", "blocked_by": []},
            {"jxb_id": "E_CHAIN", "do_jxb_id": "E_CHAIN", "kch_id": "K1", "kcmc": "c1", "blocked_by": ["D1"]},
        ],
        request_timeout_ms=3000,
        stagger_ms=0,
        max_concurrency=4,
        straggler_grace_ms=0,
    )
    # E_CHAIN must be dispatched BEFORE E_TAIL_1, E_TAIL_2, E_TAIL_3!
    assert p1.dispatch_order.index("E_CHAIN") < p1.dispatch_order.index("E_TAIL_1")
    e429 = next(r for r in res1["enroll_results"] if r["jxb_id"] == "E_429")
    assert e429["rate_limited"] is True
    assert e429["retry_after_ms"] == 10000

    # Test 2: Straggler cutoff flushes fast completed result early instead of waiting 4500ms!
    p2 = _RealTimerPortal(
        {
            "E_FAST": {"delay": 15, "status": 200, "body": '{"flag":"1","msg":"ok"}'},
            "E_SLOW": {"delay": 4500, "status": 200, "body": '{"flag":"1","msg":"ok"}'},
        }
    )
    t0 = time.monotonic()
    res2 = ShuPortalBridge(p2).execute_round2_grab_wave(
        drops=[],
        enrolls=[
            {"jxb_id": "E_FAST", "do_jxb_id": "E_FAST", "kch_id": "K1", "kcmc": "c1", "blocked_by": []},
            {"jxb_id": "E_SLOW", "do_jxb_id": "E_SLOW", "kch_id": "K2", "kcmc": "c2", "blocked_by": []},
        ],
        request_timeout_ms=5000,
        stagger_ms=0,
        max_concurrency=4,
        straggler_grace_ms=120,
    )
    elapsed_ms = (time.monotonic() - t0) * 1000
    assert elapsed_ms < 1200
    by_id = {r["jxb_id"]: r for r in res2["enroll_results"]}
    assert by_id["E_FAST"]["ok"] is True
    assert by_id["E_SLOW"]["straggler_cut"] is True
    assert by_id["E_SLOW"]["timed_out"] is True
    assert by_id["E_SLOW"]["retryable"] is True


def test_webview_anti_risk_classification_and_in_wave_short_circuit(node: str):
    harness = r"""
    const fixture = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
    const fields = { xkxnm: '2026', xkxqm: '1', xkkz_id: 'XK' };
    const document = { getElementById: (id) => ({ value: fields[id] || '' }) };
    const location = { search: '?gnmkdm=N253512' };
    const dispatched = [];
    const fetch = (url, options) => new Promise((resolve) => {
      const params = new URLSearchParams(options.body);
      const jxb = params.get('jxb_ids');
      dispatched.push(jxb);
      const spec = fixture.specs[jxb] || { delay: 10, status: 200, body: '{"flag":"1","msg":"ok"}' };
      setTimeout(() => {
        resolve({
          ok: spec.status >= 200 && spec.status < 300,
          status: spec.status,
          redirected: Boolean(spec.redirected),
          url: spec.url || url,
          headers: { get: (h) => (h.toLowerCase() === 'retry-after' ? (spec.retryAfter || '') : '') },
          text: async () => spec.body,
        });
      }, spec.delay || 10);
    });
    const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
    const run = new AsyncFunction('document', 'location', 'fetch', fixture.script);
    run(document, location, fetch).then((result) => {
      process.stdout.write(JSON.stringify({ result, dispatched }));
    }).catch((err) => {
      console.error(err);
      process.exitCode = 1;
    });
    """

    class _Portal:
        def __init__(self, specs):
            self.specs = specs
            self.dispatched = []

        def evaluate_async_js(self, script, timeout_sec):
            completed = subprocess.run(
                [node, "-e", harness],
                input=json.dumps({"script": script, "specs": self.specs}),
                capture_output=True,
                encoding="utf-8",
                check=True,
                timeout=min(timeout_sec, 6),
            )
            out = json.loads(completed.stdout)
            self.dispatched = out["dispatched"]
            return out["result"]

    # Case 1: In-wave short-circuit on not_open_yet stops remaining queued items from hitting the server!
    p_not_open = _Portal(
        {
            "E1": {"delay": 10, "status": 200, "body": json.dumps({"flag": "0", "msg": "当前不在选课时间范围内"})},
            "E2": {"delay": 30, "status": 200, "body": json.dumps({"flag": "0", "msg": "当前不在选课时间范围内"})},
            "E3": {"delay": 10, "status": 200, "body": json.dumps({"flag": "1", "msg": "ok"})},
            "E4": {"delay": 10, "status": 200, "body": json.dumps({"flag": "1", "msg": "ok"})},
        }
    )
    res_no = ShuPortalBridge(p_not_open).execute_round2_grab_wave(
        drops=[],
        enrolls=[
            {"jxb_id": f"E{i}", "do_jxb_id": f"E{i}", "kch_id": f"K{i}", "kcmc": f"c{i}", "blocked_by": []}
            for i in range(1, 5)
        ],
        stagger_ms=0,
        max_concurrency=2,
        straggler_grace_ms=0,
    )
    assert "E3" not in p_not_open.dispatched
    assert "E4" not in p_not_open.dispatched
    by_id_no = {r["jxb_id"]: r for r in res_no["enroll_results"]}
    assert by_id_no["E1"]["not_open_yet"] is True
    assert by_id_no["E3"]["skipped_wave_halt"] is True
    assert by_id_no["E4"]["skipped_wave_halt"] is True

    # Case 2: Non-login 403 -> rate_limited; business 频繁 -> rate_limited; CAPTCHA/WAF -> risk_blocked; code=4 -> validation_error
    for spec_name, specs, check_fn in [
        (
            "403_rate_limit",
            {"E1": {"status": 403, "body": "<html>Forbidden by Nginx</html>"}},
            lambda r: r["rate_limited"] is True and not r.get("risk_blocked"),
        ),
        (
            "403_waf_captcha",
            {"E1": {"status": 403, "body": "<html>安全拦截：请完成人机验证</html>"}},
            lambda r: r["risk_blocked"] is True and r["retryable"] is False,
        ),
        (
            "json_frequent",
            {"E1": {"status": 200, "body": json.dumps({"flag": "0", "msg": "操作过于频繁，请稍后再试"})}},
            lambda r: r["rate_limited"] is True,
        ),
        (
            "json_captcha",
            {"E1": {"status": 200, "body": json.dumps({"flag": "0", "msg": "请输入图形验证码后继续"})}},
            lambda r: r["risk_blocked"] is True and r["retryable"] is False,
        ),
        (
            "json_illegal",
            {"E1": {"status": 200, "body": json.dumps({"flag": "0", "msg": "非法操作，校验未通过"})}},
            lambda r: r["validation_error"] is True and r["needs_refresh"] is True,
        ),
    ]:
        p = _Portal(specs)
        out = ShuPortalBridge(p).execute_round2_grab_wave(
            drops=[],
            enrolls=[{"jxb_id": "E1", "do_jxb_id": "E1", "kch_id": "K1", "kcmc": "c1", "blocked_by": []}],
            stagger_ms=0,
            max_concurrency=1,
            straggler_grace_ms=0,
        )
        assert check_fn(out["enroll_results"][0]), f"failed classification case {spec_name}: {out}"

    # Drop code=4 must carry validation_error=True
    p_drop4 = _Portal({"D1": {"status": 200, "body": "4"}})
    out_d4 = ShuPortalBridge(p_drop4).execute_round2_grab_wave(
        drops=[{"jxb_id": "D1", "do_jxb_id": "D1", "kch_id": "K1"}],
        enrolls=[],
        stagger_ms=0,
        max_concurrency=1,
        straggler_grace_ms=0,
    )
    assert out_d4["drop_results"][0]["validation_error"] is True
    assert out_d4["drop_results"][0]["needs_refresh"] is True


def test_not_open_yet_switches_to_single_probe_and_bursts_immediately_on_open(monkeypatch):
    slept = []
    monkeypatch.setattr("shucoursehelper.round2_grabber.time.sleep", lambda _: None)
    monkeypatch.setattr(
        Round2GrabEngine,
        "_sleep_cancellable",
        lambda self, task, seconds, deadline: slept.append(seconds),
    )

    c1 = _course("J1", "K1", "星期一第1-2节{1-16周}", desire="must")
    c2 = _course("J2", "K2", "星期二第1-2节{1-16周}", desire="normal")
    c3 = _course("J3", "K3", "星期三第1-2节{1-16周}", desire="normal")
    wave_shapes = []

    class _NotOpenBridge:
        def __init__(self):
            self.wave = 0
            self.selected = []

        def fetch_selected_courses(self, **_kw):
            return list(self.selected)

        def fetch_course_classes_by_code(self, _kch, **_kw):
            return {}

        def execute_round2_grab_wave(self, *, drops, enrolls, max_concurrency=2, **_kw):
            self.wave += 1
            wave_shapes.append((len(drops), len(enrolls), max_concurrency))
            if self.wave <= 3:
                # Portal still closed for waves 1..3
                res = [{"jxb_id": enrolls[0]["jxb_id"], "ok": False, "retryable": True, "not_open_yet": True, "msg": "尚未开始选课"}]
                for extra in enrolls[1:]:
                    res.append({"jxb_id": extra["jxb_id"], "ok": False, "retryable": True, "skipped_wave_halt": True})
                return {"drop_results": [], "enroll_results": res}
            # Wave 4+: portal opens!
            out = []
            for e in enrolls:
                self.selected.append({"jxb_id": e["jxb_id"], "kch_id": e["kch_id"]})
                out.append({"jxb_id": e["jxb_id"], "ok": True, "flag": "1", "msg": "选课成功"})
            return {"drop_results": [], "enroll_results": out}

    bridge = _NotOpenBridge()
    engine = Round2GrabEngine(
        get_bridge=lambda: bridge,
        resolve_targets=lambda ids: [c for c in (c1, c2, c3) if c.jxb_id in ids],
    )
    res = engine.start(jxb_ids=["J1", "J2", "J3"], target_epoch=None, background=False)
    st = res["status"]
    assert st["summary"]["ok"] is True
    # Wave 1 sends batch with default conc=2; waves 2..4 MUST drop to single-probe (1 enroll, conc=1);
    # once wave 4 succeeds on J1, wave 5 immediately restores conc=2 for remaining J2 & J3!
    assert wave_shapes[0] == (0, 3, 2)
    assert wave_shapes[1] == (0, 1, 1)
    assert wave_shapes[2] == (0, 1, 1)
    assert wave_shapes[3] == (0, 1, 1)
    assert wave_shapes[4] == (0, 2, 2)
    # Skipped wave-halt items in wave 1 must NOT inflate total_requests (1+1+1+1+2 = 6)
    assert st["total_requests"] == 6
    # Progressive gentle backoff on not_open_yet (>= 0.35s, escalating by wave 3)
    assert slept[0] >= 0.35
    assert slept[2] > slept[0]


def test_risk_circuit_breakers_and_safe_parameter_clamping(monkeypatch):
    slept = []
    monkeypatch.setattr("shucoursehelper.round2_grabber.time.sleep", lambda _: None)
    monkeypatch.setattr(
        Round2GrabEngine,
        "_sleep_cancellable",
        lambda self, task, seconds, deadline: slept.append(seconds),
    )

    c1 = _course("J1", "K1", "星期一第1-2节{1-16周}")
    c2 = _course("J2", "K2", "星期二第1-2节{1-16周}")

    # 1. Immediate circuit-break on CAPTCHA / WAF risk_blocked (and skips rollback!)
    class _CaptchaBridge:
        def __init__(self):
            self.waves = 0

        def fetch_selected_courses(self, **_kw):
            return []

        def fetch_course_classes_by_code(self, _kch, **_kw):
            return {}

        def execute_round2_grab_wave(self, *, drops, enrolls, **_kw):
            self.waves += 1
            return {
                "drop_results": [],
                "enroll_results": [
                    {"jxb_id": enrolls[0]["jxb_id"], "ok": False, "retryable": False, "risk_blocked": True, "msg": "请完成人机验证"}
                ],
            }

    b_cap = _CaptchaBridge()
    e_cap = Round2GrabEngine(get_bridge=lambda: b_cap, resolve_targets=lambda _ids: [c1, c2])
    # Also verify aggressive caller settings get clamped safely (conc<=4, advance<=1000, duration<=600)
    r_cap = e_cap.start(
        jxb_ids=["J1", "J2"],
        target_epoch=None,
        advance_ms=5000,
        max_duration_sec=3600,
        max_concurrency=99,
        background=False,
    )
    st_cap = r_cap["status"]
    assert st_cap["advance_ms"] == 1000
    assert st_cap["max_duration_sec"] == 600
    assert st_cap["max_concurrency"] == 4
    assert b_cap.waves == 1
    assert st_cap["risk_stopped"] is True
    assert st_cap["summary"]["risk_stopped"] is True
    assert st_cap["summary"]["ok"] is False
    assert "人机验证" in st_cap["summary"]["risk_stop_reason"]

    # 2. Circuit-break after 3 consecutive validation_error waves (code=4 / 非法操作)
    class _ValidationBridge:
        def __init__(self):
            self.concurrencies = []

        def fetch_selected_courses(self, **_kw):
            return []

        def fetch_course_classes_by_code(self, _kch, **_kw):
            return {}

        def execute_round2_grab_wave(self, *, drops, enrolls, max_concurrency=2, **_kw):
            self.concurrencies.append(max_concurrency)
            return {
                "drop_results": [],
                "enroll_results": [
                    {"jxb_id": enrolls[0]["jxb_id"], "ok": False, "retryable": True, "needs_refresh": True, "validation_error": True, "msg": "非法操作"}
                ],
            }

    b_val = _ValidationBridge()
    e_val = Round2GrabEngine(get_bridge=lambda: b_val, resolve_targets=lambda _ids: [c1, c2])
    r_val = e_val.start(jxb_ids=["J1", "J2"], target_epoch=None, background=False)
    assert len(b_val.concurrencies) == 3
    assert b_val.concurrencies == [2, 1, 1]
    assert r_val["status"]["summary"]["risk_stopped"] is True
    assert "校验" in r_val["status"]["summary"]["risk_stop_reason"]

    # 3. Circuit-break after 5 consecutive rate_limited (429/403/频繁) waves with escalating backoff
    slept.clear()

    class _SustainedRateLimitBridge:
        def __init__(self):
            self.waves = 0

        def fetch_selected_courses(self, **_kw):
            return []

        def fetch_course_classes_by_code(self, _kch, **_kw):
            return {}

        def execute_round2_grab_wave(self, *, drops, enrolls, **_kw):
            self.waves += 1
            return {
                "drop_results": [],
                "enroll_results": [
                    {"jxb_id": enrolls[0]["jxb_id"], "ok": False, "retryable": True, "congestion": True, "rate_limited": True, "msg": "HTTP 403"}
                ],
            }

    b_rl = _SustainedRateLimitBridge()
    e_rl = Round2GrabEngine(get_bridge=lambda: b_rl, resolve_targets=lambda _ids: [c1])
    r_rl = e_rl.start(jxb_ids=["J1"], target_epoch=None, background=False)
    assert b_rl.waves == 5
    assert r_rl["status"]["summary"]["risk_stopped"] is True
    assert len(slept) == 4 and slept[3] > slept[0] >= 1.2

    # 4. Circuit-break after 2 consecutive auth_expired waves
    class _AuthExpiredBridge:
        def __init__(self):
            self.waves = 0

        def fetch_selected_courses(self, **_kw):
            return []

        def fetch_course_classes_by_code(self, _kch, **_kw):
            return {}

        def execute_round2_grab_wave(self, *, drops, enrolls, **_kw):
            self.waves += 1
            return {
                "drop_results": [],
                "enroll_results": [
                    {"jxb_id": enrolls[0]["jxb_id"], "ok": False, "retryable": True, "auth_expired": True, "msg": "HTTP 401"}
                ],
            }

    b_auth = _AuthExpiredBridge()
    e_auth = Round2GrabEngine(get_bridge=lambda: b_auth, resolve_targets=lambda _ids: [c1])
    r_auth = e_auth.start(jxb_ids=["J1"], target_epoch=None, background=False)
    assert b_auth.waves == 2
    assert r_auth["status"]["summary"]["risk_stopped"] is True
    assert "登录态" in r_auth["status"]["summary"]["risk_stop_reason"]
