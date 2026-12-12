import json
import shutil
import subprocess
from pathlib import Path

import pytest

from shucoursehelper.api import HelperAPI
from shucoursehelper.models import Breakdown, CourseClass
from shucoursehelper.schedule_parser import parse_schedule
from shucoursehelper.storage import CourseStorage

APP_JS = Path(__file__).resolve().parents[1] / "shucoursehelper" / "web" / "app.js"

_NODE_HARNESS = r"""
const fs = require('node:fs');
const vm = require('node:vm');

const payload = JSON.parse(fs.readFileSync(0, 'utf8'));

function makeElement(id = '') {
  return {
    id,
    value: '',
    checked: false,
    disabled: false,
    indeterminate: false,
    open: false,
    textContent: '',
    innerHTML: '',
    dataset: {},
    style: {},
    parentElement: { focus() {} },
    classList: {
      _set: new Set(),
      add(...cls) { cls.forEach((c) => this._set.add(c)); },
      remove(...cls) { cls.forEach((c) => this._set.delete(c)); },
      toggle(c, force) {
        const on = force === undefined ? !this._set.has(c) : Boolean(force);
        if (on) this._set.add(c);
        else this._set.delete(c);
        return on;
      },
      contains(c) { return this._set.has(c); },
    },
    setAttribute() {},
    removeAttribute() {},
    getAttribute() { return ''; },
    addEventListener() {},
    insertAdjacentHTML(_pos, html) { this.innerHTML += html; },
    querySelector() { return makeElement(); },
    querySelectorAll() { return []; },
    showModal() { this.open = true; },
    close() { this.open = false; },
    focus() {},
    add() {},
    matches() { return false; },
    closest() { return null; },
    contains() { return false; },
  };
}

const elements = new Map();
const getEl = (id) => {
  if (!elements.has(id)) elements.set(id, makeElement(id));
  return elements.get(id);
};

const sandbox = {
  console,
  setTimeout: () => 0,
  setInterval: () => 0,
  FormData: class {},
  Option: class { constructor(t, v) { this.text = t; this.value = v; } },
  HTMLElement: { prototype: { popover: true } },
  HTMLDialogElement: { prototype: { closedBy: 'any' } },
  document: {
    activeElement: null,
    body: makeElement('body'),
    getElementById: getEl,
    querySelector: () => null,
    querySelectorAll: () => [],
    createElement: () => makeElement(),
  },
  window: {
    __SHU_TEST_HOOKS__: true,
    addEventListener() {},
  },
};
sandbox.globalThis = sandbox.window;
vm.runInNewContext(fs.readFileSync(payload.appJsPath, 'utf8'), sandbox);

const hooks = sandbox.window.__SHU_TEST_HOOKS__;
getEl('pool-desire-filter').value = 'ALL';
hooks.applyAppState(payload.state);

// 1) Test candidate conflict & early-8AM rendering + divider + ascending conflict order
getEl('imp-exclude-early8').checked = payload.excludeEarly;
getEl('imp-reduce-conflict').checked = payload.reduceConflict;
hooks.appState.liveCandidates = payload.candidates;
const renderStats = hooks.renderLiveSearchCandidates({ preserveSelection: false });
const liveHtml = getEl('imp-live-results').innerHTML;
const rowIds = [...liveHtml.matchAll(/<tr[^>]*data-jxb="([^"]+)"/g)].map((m) => m[1]);
const hasDivider = liveHtml.includes('imp-conflict-divider');
const dividerPos = liveHtml.indexOf('imp-conflict-divider');
const beforeDividerIds = dividerPos >= 0
  ? [...liveHtml.slice(0, dividerPos).matchAll(/<tr[^>]*data-jxb="([^"]+)"/g)].map((m) => m[1])
  : rowIds;
const afterDividerIds = dividerPos >= 0
  ? [...liveHtml.slice(dividerPos).matchAll(/<tr[^>]*data-jxb="([^"]+)"/g)].map((m) => m[1])
  : [];

// 2) Test multi-arrangement diff across payload.compareRanks
let diffResult = null;
let ttDiff = null;
if (payload.compareRanks && payload.compareRanks.length >= 2) {
  hooks.appState.compareRanks = payload.compareRanks;
  hooks.appState.diffBaseRank = payload.baseRank || payload.compareRanks[0];
  hooks.appState.diffOnlyChanges = Boolean(payload.diffOnlyChanges);
  hooks.appState.diffPreviewActive = true;
  hooks.renderArrDiffModal();
  const selected = hooks.appState.arrangements.filter((a) => payload.compareRanks.includes(a.rank));
  const base = selected.find((a) => a.rank === hooks.appState.diffBaseRank) || selected[0];
  const diff = hooks.buildMultiArrangementDiff(selected, base);
  diffResult = {
    commonCount: diff.commonCount,
    swapCount: diff.swapCount,
    presenceCount: diff.presenceCount,
    earlyCounts: Object.fromEntries(diff.earlyCounts),
    groupKinds: diff.groups.map((g) => [g.key, g.kind]),
    modalHtml: getEl('arr-diff-body').innerHTML,
    summaryText: getEl('arr-diff-summary').textContent,
  };
  const ctx = hooks.buildTimetableDiffContext();
  ttDiff = {
    commonCount: ctx.commonCount,
    diffCount: ctx.diffCount,
    roles: Object.fromEntries([...ctx.metaByJxb.entries()].map(([k, v]) => [k, v.role])),
  };
}

process.stdout.write(JSON.stringify({
  renderStats,
  rowIds,
  hasDivider,
  beforeDividerIds,
  afterDividerIds,
  diffResult,
  ttDiff,
}));
"""


@pytest.fixture
def node():
    binary = shutil.which("node")
    if not binary:
        pytest.skip("Node.js required for frontend UI unit tests")
    return binary


def _cand(jxb_id: str, kch_id: str, schedule_text: str) -> dict:
    return {
        "jxb_id": jxb_id,
        "kch_id": kch_id,
        "kcmc": f"候选_{jxb_id}",
        "jxbmc": f"候选_{jxb_id}-01",
        "credits": 2.0,
        "teacher": "测试教师",
        "teacher_title": "讲师",
        "schedule_text": schedule_text,
        "campus": "宝山主区",
        "capacity": 80,
        "ref_enrolled": 40,
        "slots": [s.to_dict() for s in parse_schedule(schedule_text)],
        "probability": {"p": 0.75, "p_percent": 75.0, "tier": "plan"},
    }


def _run_frontend(node: str, payload: dict) -> dict:
    completed = subprocess.run(
        [node, "-e", _NODE_HARNESS],
        input=json.dumps({"appJsPath": str(APP_JS), **payload}),
        capture_output=True,
        encoding="utf-8",
        check=True,
        timeout=5,
    )
    return json.loads(completed.stdout)


def test_import_search_excludes_early8_and_sorts_conflicts_below_divider(tmp_path: Path, node: str):
    api = HelperAPI(CourseStorage(tmp_path / "ui.sqlite3"))
    state = api.load_demo_data()["state"]
    # Demo courses occupy:
    # - Mon 1-2: DEMO_GBK_0001 & DEMO_AI_0001 (2 classes)
    # - Mon 5-6: DEMO_GBK_0004 & DEMO_CO_0002 (2 classes)
    # - Tue 3-4: DEMO_DS_0001 (1 class)
    # - Wed 9-11: DEMO_ART_0001 (1 class, 3 periods * 16 weeks = 48 units)
    # - Wed 5-6 (1-8周): DEMO_GBK_0004 (1 class, 2 periods * 8 weeks = 16 units)
    candidates = [
        _cand("C_CONF_3", "NEW1", "星期一第5-6节{1-16周}\n星期二第3-4节{1-16周}"),  # 3 conflicts (GBK_0004, CO_0002, DS_0001)
        _cand("C_EARLY", "NEW2", "星期四第1-2节{1-16周}"),                            # early-8AM!
        _cand("C_FREE_1", "NEW3", "星期四第5-6节{1-16周}"),                           # 0 conflicts
        _cand("C_CONF_1_HEAVY", "NEW4", "星期三第9-11节{1-16周}"),                    # 1 conflict (48 units)
        _cand("C_CONF_2", "NEW5", "星期一第5-6节{1-16周}"),                           # 2 conflicts (GBK_0004, CO_0002)
        _cand("C_FREE_2", "NEW6", "星期五第7-8节{1-16周}"),                           # 0 conflicts
        _cand("C_CONF_1_LIGHT", "NEW7", "星期三第5-6节{1-8周}"),                      # 1 conflict (16 units)
    ]

    res = _run_frontend(
        node,
        {
            "state": state,
            "candidates": candidates,
            "excludeEarly": True,
            "reduceConflict": True,
        },
    )

    assert res["renderStats"] == {
        "totalCount": 7,
        "visibleCount": 6,
        "hiddenEarlyCount": 1,
        "noConflictCount": 2,
        "conflictCount": 4,
    }
    assert "C_EARLY" not in res["rowIds"]
    assert res["hasDivider"] is True
    assert res["beforeDividerIds"] == ["C_FREE_1", "C_FREE_2"]
    # Below the divider: 1 conflict (light -> heavy), then 2 conflicts, then 3 conflicts!
    assert res["afterDividerIds"] == [
        "C_CONF_1_LIGHT",
        "C_CONF_1_HEAVY",
        "C_CONF_2",
        "C_CONF_3",
    ]


def test_multi_arrangement_diff_modal_and_timetable_roles(tmp_path: Path, node: str):
    storage = CourseStorage(tmp_path / "diff.sqlite3")
    # Common course included in every arrangement
    storage.upsert_course(
        CourseClass(
            jxb_id="COMMON_1",
            kch_id="K_COMMON",
            kcmc="公共必修课",
            jxbmc="公共必修课-01",
            teacher="王老师",
            credits=3.0,
            schedule_text="星期四第5-6节{1-16周}",
            desire="must",
            capacity=100,
            breakdown=Breakdown(plan_count=50, total_real=50),
        )
    )
    # Same kch_id with two sections (swap between section A and section B)
    storage.upsert_course(
        CourseClass(
            jxb_id="SWAP_A",
            kch_id="K_SWAP",
            kcmc="数据结构",
            jxbmc="数据结构-01",
            teacher="甲老师",
            credits=4.0,
            schedule_text="星期二第3-4节{1-16周}",
            desire="must",
            capacity=100,
            breakdown=Breakdown(plan_count=100, total_real=100),
        )
    )
    storage.upsert_course(
        CourseClass(
            jxb_id="SWAP_B",
            kch_id="K_SWAP",
            kcmc="数据结构",
            jxbmc="数据结构-02",
            teacher="乙老师",
            credits=4.0,
            schedule_text="星期一第1-2节{1-16周}",
            desire="must",
            capacity=80,
            breakdown=Breakdown(plan_count=100, total_real=100),
        )
    )
    # Mutually exclusive electives causing presence diff across plans
    storage.upsert_course(
        CourseClass(
            jxb_id="ELEC_1",
            kch_id="K_ELEC1",
            kcmc="电影赏析",
            jxbmc="电影赏析-01",
            teacher="林老师",
            credits=2.0,
            schedule_text="星期五第5-6节{1-16周}",
            desire="normal",
            capacity=90,
            breakdown=Breakdown(plan_count=100, total_real=100),
        )
    )
    storage.upsert_course(
        CourseClass(
            jxb_id="ELEC_2",
            kch_id="K_ELEC2",
            kcmc="音乐鉴赏",
            jxbmc="音乐鉴赏-01",
            teacher="周老师",
            credits=2.0,
            schedule_text="星期五第5-6节{1-16周}",
            desire="normal",
            capacity=85,
            breakdown=Breakdown(plan_count=100, total_real=100),
        )
    )

    api = HelperAPI(storage)
    state = api.get_app_state()
    assert len(state["arrangements"]) == 4

    res = _run_frontend(
        node,
        {
            "state": state,
            "candidates": [],
            "excludeEarly": False,
            "reduceConflict": False,
            "compareRanks": [1, 2, 3],
            "baseRank": 1,
        },
    )

    diff = res["diffResult"]
    assert diff["commonCount"] == 1
    assert diff["swapCount"] == 1
    assert diff["presenceCount"] == 2
    assert diff["groupKinds"] == [
        ["kch:K_SWAP", "swap"],
        ["kch:K_ELEC1", "presence"],
        ["kch:K_ELEC2", "presence"],
        ["kch:K_COMMON", "common"],
    ]
    assert "⇄ 换班" in diff["modalHtml"]
    assert "+ 新增" in diff["modalHtml"]
    assert "− 移出" in diff["modalHtml"]
    assert "对比 3 个方案（基准 #1）" in diff["summaryText"]

    tt = res["ttDiff"]
    assert tt["commonCount"] == 1
    assert tt["roles"]["COMMON_1"] == "common"
    assert tt["roles"]["SWAP_A"] == "base"
    assert tt["roles"]["SWAP_B"] == "alt"


def test_zero_capacity_renders_placeholder_without_slash_zero_and_preserves_saved_desire(tmp_path: Path, node: str):
    storage = CourseStorage(tmp_path / "zero_cap_ui.sqlite3")
    storage.upsert_course(
        CourseClass(
            jxb_id="SAVED_ZERO",
            kch_id="K_ZERO",
            kcmc="毛概",
            jxbmc="毛概-0009",
            schedule_text="星期一第3-4节{1-16周}",
            desire="must",
            capacity=0,
            source="page_scan",
            breakdown=Breakdown(preset_count=38, plan_count=2, total_real=40),
        ),
        round_mode="round2",
    )
    api = HelperAPI(storage)
    state = api.set_mode("round2")
    cand = {
        **_cand("SAVED_ZERO", "K_ZERO", "星期一第3-4节{1-16周}"),
        "capacity": 0,
        "breakdown": {"preset_count": 38, "plan_count": 2, "senior_count": 0, "other_count": 0, "total_real": 40},
        "probability": {"p": None, "p_percent": None, "tier": "plan"},
    }
    completed = subprocess.run(
        [
            node,
            "-e",
            _NODE_HARNESS.replace(
                "process.stdout.write(JSON.stringify({",
                "process.stdout.write(JSON.stringify({\n  liveHtml,\n  ttHtml: getEl('timetable-grid').innerHTML,\n  r2Html: getEl('round2-list').innerHTML,",
            ),
        ],
        input=json.dumps(
            {
                "appJsPath": str(APP_JS),
                "state": state,
                "candidates": [cand],
                "excludeEarly": False,
                "reduceConflict": False,
            }
        ),
        capture_output=True,
        encoding="utf-8",
        check=True,
        timeout=5,
    )
    out = json.loads(completed.stdout)
    assert "实40/?" in out["liveHtml"]
    assert "实40/0" not in out["liveHtml"]
    assert '<option value="must" selected>' in out["liveHtml"]
    assert "实40/?" in out["ttHtml"]
    assert "容量待补全" in out["r2Html"]
    assert "超容" not in out["r2Html"]


def test_round2_ui_hides_full_candidates_disables_full_checkbox_and_renders_grab_monitor(tmp_path: Path, node: str):
    storage = CourseStorage(tmp_path / "r2_ui.sqlite3")
    storage.upsert_course(
        CourseClass(
            jxb_id="R2_ENROLLED",
            kch_id="K_EN",
            kcmc="已选课程",
            jxbmc="已选课程-01",
            schedule_text="星期一第1-2节{1-16周}",
            capacity=60,
            ref_enrolled=68,
            is_enrolled=True,
            source="page_scan",
        ),
        round_mode="round2",
    )
    storage.upsert_course(
        CourseClass(
            jxb_id="R2_OPEN",
            kch_id="K_OP",
            kcmc="未满新课",
            jxbmc="未满新课-01",
            schedule_text="星期二第3-4节{1-16周}",
            capacity=80,
            ref_enrolled=70,
            source="live_search",
        ),
        round_mode="round2",
    )
    api = HelperAPI(storage)
    state = api.set_mode("round2")

    candidates = [
        {**_cand("C_FULL", "K_F", "星期三第5-6节{1-16周}"), "capacity": 50, "ref_enrolled": 50},
        {**_cand("C_OPEN", "K_O", "星期四第5-6节{1-16周}"), "capacity": 50, "ref_enrolled": 42},
        {**_cand("R2_ENROLLED", "K_EN", "星期一第1-2节{1-16周}"), "capacity": 60, "ref_enrolled": 68, "is_enrolled": True},
    ]

    r2_harness = _NODE_HARNESS.replace(
        "process.stdout.write(JSON.stringify({",
        r"""
const hiddenStats = hooks.renderLiveSearchCandidates({ preserveSelection: false });
const hiddenHtml = getEl('imp-live-results').innerHTML;
getEl('imp-hide-full').checked = false;
const shownStats = hooks.renderLiveSearchCandidates({ preserveSelection: false });
const shownHtml = getEl('imp-live-results').innerHTML;
hooks.renderGrabMonitor({
  status: 'running',
  arrangement_rank: 1,
  health_state: 'outage_404',
  in_probe_mode: true,
  current_backoff_ms: 1200,
  wave_count: 5,
  total_requests: 9,
  http_404_count: 4,
  congestion_count: 4,
  max_duration_sec: 300,
  drops: [{ name: '旧课-01', kch_id: 'K_OLD', status: 'pending', attempts: 3, last_msg: 'HTTP 404', elapsed_ms: 40 }],
  enrolls: [{ name: '未满新课-01', kch_id: 'K_OP', desire: 'must', status: 'done', attempts: 1, last_msg: '选课成功', elapsed_ms: 120 }],
  rollbacks: [],
  events: [{ ts: '13:00:01.000', level: 'warn', name: '第 5 轮', msg: '网站返回 404，已切入单探针轻负载探测', elapsed_ms: 0 }],
});
process.stdout.write(JSON.stringify({
  hiddenStats,
  hiddenHtml,
  shownHtml,
  arrHtml: getEl('arrangements-list').innerHTML,
  ttHtml: getEl('timetable-grid').innerHTML,
  poolHtml: getEl('pool-list').innerHTML,
  r2Html: getEl('round2-list').innerHTML,
  grabBanner: getEl('grab-live-banner').innerHTML,
  grabMetrics: getEl('grab-live-metrics').innerHTML,
""",
    )

    completed = subprocess.run(
        [node, "-e", r2_harness],
        input=json.dumps(
            {
                "appJsPath": str(APP_JS),
                "state": state,
                "candidates": candidates,
                "excludeEarly": False,
                "reduceConflict": False,
            }
        ),
        capture_output=True,
        encoding="utf-8",
        check=True,
        timeout=5,
    )
    out = json.loads(completed.stdout)

    # Default hide-full in Round 2 hides C_FULL, keeps C_OPEN and already-enrolled R2_ENROLLED
    assert out["hiddenStats"]["hiddenFullCount"] == 1
    assert 'data-jxb="C_FULL"' not in out["hiddenHtml"]
    assert 'data-jxb="C_OPEN"' in out["hiddenHtml"]
    assert 'data-jxb="R2_ENROLLED"' in out["hiddenHtml"]
    assert "剩余名额" in out["hiddenHtml"]
    assert "选上概率" not in out["hiddenHtml"]

    # When hide-full is unchecked, C_FULL is visible but its checkbox is disabled!
    assert 'data-jxb="C_FULL"' in out["shownHtml"]
    assert "已满 · 不可导入" in out["shownHtml"]
    assert "disabled" in out["shownHtml"]

    # Arrangements & timetable in Round 2 omit probability and show Round 2 grab action + seats
    assert "联合概率" not in out["arrHtml"]
    assert "定时抢课" in out["arrHtml"]
    assert "可选 2 门" in out["arrHtml"]
    assert "已选" in out["ttHtml"]

    # Enrolled course defaults to non-over-capacity (clamped 60/60, never 68/60) and
    # shows ONLY the 「已选」 badge in the same slot as remaining/over-capacity (no 已满/超容/余量)
    for html_view in (out["ttHtml"], out["arrHtml"], out["poolHtml"], out["r2Html"], out["hiddenHtml"]):
        assert "超容" not in html_view
        assert "68/60" not in html_view
        assert "已满" not in html_view
    # Pool & Round2 cards place 「已选」 and 「余 10」 in the exact same top-right badge slot
    assert '<span class="mini-pill mini-enrolled" title="教务当前已选">已选</span>' in out["poolHtml"]
    assert '<span class="mini-pill mini-p-high" title="当前剩余名额">余 10</span>' in out["poolHtml"]
    assert '<span class="metric-tag good">已选</span>' in out["r2Html"]
    assert '<span class="metric-tag good">余 10</span>' in out["r2Html"]
    assert out["r2Html"].count("已选</span>") == 1
    # Import table row for R2_ENROLLED puts 「已选」 in the 6th column with no duplicate 教务已选 tag
    assert "教务已选</span>" not in out["hiddenHtml"]
    assert '<td class="imp-probability"><span class="mini-pill mini-enrolled" title="教务当前已选">已选</span></td>' in out["hiddenHtml"]

    # Grab monitor shows 404 single-probe status & telemetry
    assert "单探针抗压探测中" in out["grabBanner"]
    assert "4 / 4" in out["grabMetrics"]


def test_current_timetable_view_and_cross_strategy_plus_enrolled_diff_preview(tmp_path: Path, node: str):
    storage = CourseStorage(tmp_path / "cross_strat_diff.sqlite3")
    # Enrolled course kept across all 3 strategies
    storage.upsert_course(
        CourseClass(
            jxb_id="EN_KEEP",
            kch_id="K_KEEP",
            kcmc="线代",
            jxbmc="线代-01",
            teacher="陈老师",
            credits=3.0,
            schedule_text="星期四第5-6节{1-16周}",
            desire="must",
            capacity=100,
            breakdown=Breakdown(plan_count=100, senior_count=10, total_real=110),  # p = 90%
            is_enrolled=True,
        )
    )
    # Enrolled course that conflicts with Mon 1-2 candidates (so schemes drop/replace it)
    storage.upsert_course(
        CourseClass(
            jxb_id="EN_OLD",
            kch_id="K_OLD",
            kcmc="旧选修",
            jxbmc="旧选修-01",
            teacher="赵老师",
            credits=2.0,
            schedule_text="星期一第1-2节{1-16周}",
            desire="optional",
            capacity=100,
            breakdown=Breakdown(plan_count=100, senior_count=50, total_real=150),  # p = 50%
            is_enrolled=True,
        )
    )
    # Wins in `balanced` (MUST desire)
    storage.upsert_course(
        CourseClass(
            jxb_id="CAND_MUST",
            kch_id="K_MUST",
            kcmc="操作系统",
            jxbmc="操作系统-01",
            teacher="刘老师",
            credits=4.0,
            schedule_text="星期一第1-2节{1-16周}",
            desire="must",
            capacity=100,
            breakdown=Breakdown(plan_count=100, senior_count=60, total_real=160),  # p = 40%
        )
    )
    # Wins in `joint_probability` (100% probability -> joint 90%)
    storage.upsert_course(
        CourseClass(
            jxb_id="CAND_HIGH_P",
            kch_id="K_HIGH",
            kcmc="概率导论",
            jxbmc="概率导论-01",
            teacher="孙老师",
            credits=2.0,
            schedule_text="星期一第1-2节{1-16周}",
            desire="normal",
            capacity=100,
            breakdown=Breakdown(plan_count=80, total_real=80),  # p = 100%
        )
    )
    # Two non-overlapping 85% courses on Mon 1 & Mon 2 -> 3 stable courses (>=80%), wins in `stable_courses`
    storage.upsert_course(
        CourseClass(
            jxb_id="CAND_STABLE_1",
            kch_id="K_ST1",
            kcmc="稳选课甲",
            jxbmc="稳选课甲-01",
            teacher="吴老师",
            credits=1.0,
            schedule_text="星期一第1节{1-16周}",
            desire="optional",
            capacity=100,
            breakdown=Breakdown(plan_count=100, senior_count=15, total_real=115),  # p = 85%
        )
    )
    storage.upsert_course(
        CourseClass(
            jxb_id="CAND_STABLE_2",
            kch_id="K_ST2",
            kcmc="稳选课乙",
            jxbmc="稳选课乙-01",
            teacher="郑老师",
            credits=1.0,
            schedule_text="星期一第2节{1-16周}",
            desire="optional",
            capacity=100,
            breakdown=Breakdown(plan_count=100, senior_count=15, total_real=115),  # p = 85%
        )
    )

    api = HelperAPI(storage)
    state = api.get_app_state()
    by_strat = state["arrangements_by_strategy"]
    assert set(by_strat["balanced"][0]["jxb_ids"]) == {"EN_KEEP", "CAND_MUST"}
    assert set(by_strat["joint_probability"][0]["jxb_ids"]) == {"EN_KEEP", "CAND_HIGH_P"}
    assert set(by_strat["stable_courses"][0]["jxb_ids"]) == {"EN_KEEP", "CAND_STABLE_1", "CAND_STABLE_2"}

    harness = _NODE_HARNESS.replace(
        "process.stdout.write(JSON.stringify({",
        r"""
// A) Switch to "目前课表" view
hooks.appState.timetableView = 'enrolled';
hooks.renderTimetable();
hooks.renderEnrolledTab();
const enrolledTtHtml = getEl('timetable-grid').innerHTML;
const enrolledIndicator = getEl('view-indicator').textContent;
const enrolledTabHtml = getEl('enrolled-list').innerHTML;
const enrolledBadge = getEl('badge-tt-enrolled').textContent;

// B) Cross-3-strategy Diff + timetable overlay
hooks.openCrossStrategyDiff({ openDialog: true, previewOnTimetable: true });
const crossSummary = getEl('arr-diff-summary').textContent;
const crossModalHtml = getEl('arr-diff-body').innerHTML;
const crossCtx = hooks.buildTimetableDiffContext();
const crossRoles = Object.fromEntries([...crossCtx.metaByJxb.entries()].map(([k, v]) => [k, v.role]));

// C) Diff against Currently Enrolled Timetable ("目前课表") + timetable overlay
hooks.openEnrolledDiff(['balanced:1', 'joint_probability:1'], { openDialog: true, previewOnTimetable: true });
const enDiffSummary = getEl('arr-diff-summary').textContent;
const enDiffModalHtml = getEl('arr-diff-body').innerHTML;
const enDiffTtHtml = getEl('timetable-grid').innerHTML;
const enDiffCtx = hooks.buildTimetableDiffContext();
const enDiffRoles = Object.fromEntries([...enDiffCtx.metaByJxb.entries()].map(([k, v]) => [k, { role: v.role, label: v.label }]));
const enLegendBase = getEl('diff-legend-base').textContent;
const enLegendCommon = getEl('diff-legend-common').textContent;

process.stdout.write(JSON.stringify({
  enrolledTtHtml,
  enrolledIndicator,
  enrolledTabHtml,
  enrolledBadge,
  crossSummary,
  crossModalHtml,
  crossRoles,
  enDiffSummary,
  enDiffModalHtml,
  enDiffTtHtml,
  enDiffRoles,
  enLegendBase,
  enLegendCommon,
""",
    )

    completed = subprocess.run(
        [node, "-e", harness],
        input=json.dumps(
            {
                "appJsPath": str(APP_JS),
                "state": state,
                "candidates": [],
                "excludeEarly": False,
                "reduceConflict": False,
            }
        ),
        capture_output=True,
        encoding="utf-8",
        check=True,
        timeout=5,
    )
    out = json.loads(completed.stdout)

    # 1) "目前课表" shows ONLY enrolled courses
    assert out["enrolledBadge"] == "2"
    assert "目前课表（已选 2 门" in out["enrolledIndicator"]
    assert 'data-jxb="EN_KEEP"' in out["enrolledTtHtml"]
    assert 'data-jxb="EN_OLD"' in out["enrolledTtHtml"]
    assert 'data-jxb="CAND_MUST"' not in out["enrolledTtHtml"]
    assert 'data-jxb="CAND_HIGH_P"' not in out["enrolledTtHtml"]
    assert "线代-01" in out["enrolledTabHtml"]
    assert "旧选修-01" in out["enrolledTabHtml"]
    assert "操作系统-01" not in out["enrolledTabHtml"]

    # 2) Cross-3-strategy diff includes balanced, joint_probability, and stable_courses #1 simultaneously
    assert "对比 3 个方案（基准 综合 #1）" in out["crossSummary"]
    assert "综合 #1" in out["crossModalHtml"]
    assert "全选 #1" in out["crossModalHtml"]
    assert "稳选 #1" in out["crossModalHtml"]
    assert out["crossRoles"] == {
        "EN_KEEP": "common",
        "CAND_MUST": "base",
        "CAND_HIGH_P": "alt",
        "CAND_STABLE_1": "alt",
        "CAND_STABLE_2": "alt",
    }

    # 3) Enrolled timetable diff compares against "目前课表" as base & previews on timetable
    assert "对比 3 个方案（基准 目前课表）" in out["enDiffSummary"]
    assert "目前课表（已选）" in out["enDiffModalHtml"]
    assert "将退选 旧选修-01" in out["enDiffModalHtml"]
    assert "+ 新增" in out["enDiffModalHtml"]
    assert out["enDiffRoles"]["EN_KEEP"] == {"role": "common", "label": "保留"}
    assert out["enDiffRoles"]["EN_OLD"] == {"role": "base", "label": "仅目前课表"}
    assert out["enDiffRoles"]["CAND_MUST"]["role"] == "alt"
    assert out["enDiffRoles"]["CAND_HIGH_P"]["role"] == "alt"
    assert 'data-jxb="EN_OLD"' in out["enDiffTtHtml"]
    assert 'data-jxb="CAND_MUST"' in out["enDiffTtHtml"]
    assert out["enLegendCommon"] == "保持不变（共有）"
    assert out["enLegendBase"] == "仅目前课表（将退选）"
