import json
import shutil
import subprocess
from unittest.mock import Mock

import pytest

from shucoursehelper.api import HelperAPI
from shucoursehelper.shu_bridge import ShuPortalBridge
from shucoursehelper.storage import CourseStorage


_RUN_PORTAL_SCRIPT = """
const fixture = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const fields = { xkxnm: '2026', xkxqm: '1', xkkz_id: 'fixture' };
const document = { getElementById: (id) => ({ value: fields[id] || '' }) };
const location = { search: '?gnmkdm=N253512' };
const calls = [];
const performance = { now: () => clock };
let clock = 0;

const fetch = async (url, options) => {
  const params = new URLSearchParams(options.body);
  let data;
  if (url.includes('PartDisplay')) {
    const start = Number(params.get('kspage'));
    const end = Number(params.get('jspage'));
    calls.push(['list', start, end, params.get('filter_list[0]')]);
    data = { tmpList: fixture.rows.slice(start - 1, end) };
  } else if (url.includes('JxbWithKch')) {
    const courseId = params.get('kch_id');
    calls.push(['detail', courseId]);
    const status = fixture.statuses[courseId];
    if (status) return { ok: false, status };
    if (fixture.invalid_json.includes(courseId)) {
      return { ok: true, json: async () => { throw new SyntaxError('invalid fixture JSON'); } };
    }
    data = fixture.classes[courseId];
    if (!data) throw new Error(`Unexpected course detail request: ${courseId}`);
  } else {
    throw new Error(`Unexpected request: ${url}`);
  }
  return { ok: true, status: 200, json: async () => data };
};

const setTimeout = (resolve, delay) => {
  calls.push(['wait', delay]);
  clock += delay;
  resolve();
};
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
const run = new AsyncFunction('document', 'location', 'fetch', 'setTimeout', 'performance', fixture.script);
run(document, location, fetch, setTimeout, performance).then((result) => {
  process.stdout.write(JSON.stringify({ result, calls }));
}).catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
"""


class _FixturePortal:
    def __init__(self, node, classes, rows=None, *, statuses=None, invalid_json=()):
        self.node = node
        self.classes = classes
        self.rows = rows if rows is not None else [
            {"kch_id": course_id, "jxb_id": section["jxb_id"]}
            for course_id, sections in classes.items()
            for section in sections
        ]
        self.statuses = statuses or {}
        self.invalid_json = invalid_json
        self.calls = []

    def evaluate_async_js(self, script, timeout_sec):
        completed = subprocess.run(
            [self.node, "-e", _RUN_PORTAL_SCRIPT],
            input=json.dumps({
                "rows": self.rows, "classes": self.classes, "script": script,
                "statuses": self.statuses, "invalid_json": self.invalid_json,
            }),
            capture_output=True,
            encoding="utf-8",
            check=True,
            timeout=min(timeout_sec, 5),
        )
        output = json.loads(completed.stdout)
        self.calls.extend(output["calls"])
        return output["result"]


@pytest.fixture
def node():
    binary = shutil.which("node")
    if not binary:
        pytest.skip("Node.js required to exercise the generated portal JavaScript")
    return binary


def _section(section_id, schedule, **details):
    return {"jxb_id": section_id, "sksj": schedule, **details}


def test_live_search_filters_the_same_slot_and_checks_past_eight_groups(tmp_path, node):
    wrong_slot = "周一第8节{1-8周}<br/>周二第3节{1-8周}"
    classes = {f"C{i}": [_section(f"J{i}", wrong_slot)] for i in range(1, 9)}
    classes["C9"] = [
        _section("WRONG_SECTION", "星期一第5-6节"),
        _section("WRONG_LENGTH", "星期一第2-3节<br/>星期二第2-4节"),
        _section("MATCH", "星期一第4-2节{1-16周}"),
        _section("TBD", "待安排"),
    ]
    portal = _FixturePortal(node, classes)
    api = HelperAPI(CourseStorage(tmp_path / "courses.sqlite"), portal)
    api.bridge.fetch_breakdown = Mock(return_value={"total_real": 25})

    result = api.search_live_courses("", schedule_filter={"day": 1, "end_period": 3, "period_count": 3})

    assert result["ok"], result
    assert [course["kch_id"] for course in result["courses"]] == ["C9"]
    assert [course["jxb_id"] for course in result["candidates"]] == ["MATCH"]
    assert result["candidates"][0]["breakdown"]["total_real"] == 25
    api.bridge.fetch_breakdown.assert_called_once_with("C9", "MATCH")
    assert [call[1] for call in portal.calls if call[0] == "detail"] == list(classes)
    assert [call[1] for call in portal.calls if call[0] == "wait"] == [200] * 8


def test_live_search_resumes_at_the_first_unread_course(tmp_path, node):
    classes = {f"C{i}": [_section(f"J{i}", "星期一第1节")] for i in range(1, 18)}
    classes["C18"] = [_section("MATCH", "周三第4节")]
    portal = _FixturePortal(node, classes)
    api = HelperAPI(CourseStorage(tmp_path / "courses.sqlite"), portal)
    schedule_filter = {"day": 3}

    first = api.search_live_courses("关键词", False, schedule_filter=schedule_filter)
    assert first["ok"], first
    assert first["candidates"] == []
    assert first["has_more"]
    assert first["next_offset"] == 17

    second = api.search_live_courses(
        "关键词", False, schedule_filter=schedule_filter, search_offset=first["next_offset"]
    )
    assert second["ok"], second
    assert [course["jxb_id"] for course in second["candidates"]] == ["MATCH"]
    assert not second["has_more"]
    assert second["next_offset"] is None
    assert [call for call in portal.calls if call[0] == "list"] == [
        ["list", 1, 40, "关键词"], ["list", 17, 56, "关键词"]
    ]
    assert [call[1] for call in portal.calls if call[0] == "detail"] == list(classes)


def test_resolve_enrollment_identifier_expands_only_exact_course(node):
    classes = {f"C12{i}": [_section(f"J{i}", "")] for i in range(4)}
    classes["C12"] = [_section("OTHER", ""), _section("TARGET", "", do_jxb_id="FRESH")]
    portal = _FixturePortal(node, classes)

    result = ShuPortalBridge(portal).resolve_fresh_do_jxb_id("C12", "TARGET")

    assert result["do_jxb_id"] == "FRESH"
    assert portal.calls == [["list", 1, 40, "C12"], ["detail", "C12"]]


def test_keyword_search_can_resume_after_eight_courses(tmp_path, node):
    classes = {f"C{i}": [_section(f"J{i}", "")] for i in range(1, 11)}
    portal = _FixturePortal(node, classes)
    api = HelperAPI(CourseStorage(tmp_path / "courses.sqlite"), portal)

    first = api.search_live_courses("关键词", False)
    assert first["ok"] and first["has_more"] and first["next_offset"] == 9
    assert [item["jxb_id"] for item in first["candidates"]] == [f"J{i}" for i in range(1, 9)]
    second = api.search_live_courses("关键词", False, search_offset=first["next_offset"])
    assert second["ok"] and not second["has_more"]
    assert [item["jxb_id"] for item in second["candidates"]] == ["J9", "J10"]


def test_search_preserves_successful_rows_when_detail_requests_fail(tmp_path, node):
    classes = {f"C{i}": [_section(f"J{i}", "")] for i in range(1, 5)}
    portal = _FixturePortal(node, classes, statuses={"C2": 503}, invalid_json=("C3",))
    api = HelperAPI(CourseStorage(tmp_path / "courses.sqlite"), portal)

    result = api.search_live_courses("关键词", False)

    assert result["ok"] and result["partial"]
    assert "2 门课程" in result["warning"]
    assert [item["jxb_id"] for item in result["candidates"]] == ["J1", "J4"]


def test_search_uses_summary_schedule_and_stops_on_rate_limit(tmp_path, node):
    classes = {"C1": [_section("J1", "")], "C2": [_section("J2", "")], "C3": [_section("J3", "")]}
    rows = [
        {"kch_id": "C1", "jxb_id": "J1", "sksj": "星期一&nbsp;第2-3节"},
        {"kch_id": "C2", "jxb_id": "J2"},
        {"kch_id": "C3", "jxb_id": "J3"},
    ]
    portal = _FixturePortal(node, classes, rows, statuses={"C2": 429})
    api = HelperAPI(CourseStorage(tmp_path / "courses.sqlite"), portal)

    result = api.search_live_courses("", False, schedule_filter={"day": 1, "period_count": 2})

    assert result["ok"] and result["partial"] and "过于频繁" in result["warning"]
    assert [item["jxb_id"] for item in result["candidates"]] == ["J1"]
    assert [call[1] for call in portal.calls if call[0] == "detail"] == ["C1", "C2"]


@pytest.mark.parametrize(
    ("schedule_filter", "search_offset"),
    [
        ({"day": 8}, 1),
        ({"start_period": 4, "end_period": 3}, 1),
        ({"day": True}, 1),
        ({"period_count": 14}, 1),
        ({"exclude_early_morning": 1}, 1),
        ({"exclude_early_morning": "yes"}, 1),
        ({}, 0),
    ],
)
def test_live_search_rejects_invalid_filters_before_contacting_portal(tmp_path, schedule_filter, search_offset):
    portal = Mock()
    api = HelperAPI(CourseStorage(tmp_path / "courses.sqlite"), portal)

    result = api.search_live_courses("", schedule_filter=schedule_filter, search_offset=search_offset)

    assert not result["ok"]
    assert result["error"]
    portal.evaluate_async_js.assert_not_called()


def test_live_search_excludes_early_morning_classes_alone_and_with_day_filter(tmp_path, node):
    classes = {f"EARLY_{i}": [_section(f"JE_{i}", "星期一第1-2节{1-16周}")] for i in range(1, 10)}
    classes["MIXED"] = [
        _section("EARLY_P12", "星期一第1-2节{1-16周}"),
        _section("EARLY_P2", "星期三第2-3节{1-16周}"),
        _section("MULTI_WITH_EARLY", "星期二第3-4节{1-16周}<br/>星期四第1-2节{1-16周}"),
        _section("TUE_SAFE", "星期二第3-4节{1-16周}<br/>星期四第5-6节{1-16周}"),
        _section("WED_SAFE", "星期三第5-6节{1-16周}"),
        _section("TBD_SAFE", "待安排"),
    ]
    portal = _FixturePortal(node, classes)
    api = HelperAPI(CourseStorage(tmp_path / "courses.sqlite"), portal)

    # 1) Exclude early morning alone: scans past 9 pure-early courses and keeps only non-early sections
    only_no_early = api.search_live_courses("", False, schedule_filter={"exclude_early_morning": True})
    assert only_no_early["ok"], only_no_early
    assert [c["kch_id"] for c in only_no_early["courses"]] == ["MIXED"]
    assert [c["jxb_id"] for c in only_no_early["candidates"]] == ["TUE_SAFE", "WED_SAFE", "TBD_SAFE"]

    # 2) Combine Tuesday filter + exclude early morning: MULTI_WITH_EARLY must still be rejected due to Thu 1-2
    tue_no_early = api.search_live_courses(
        "", False, schedule_filter={"day": 2, "exclude_early_morning": True}
    )
    assert tue_no_early["ok"], tue_no_early
    assert [c["jxb_id"] for c in tue_no_early["candidates"]] == ["TUE_SAFE"]


def test_search_and_exact_lookup_recover_capacity_from_fallback_fields_and_hidden_part_list(node):
    # 1) When detail jxbrl is '0', fall back to PartDisplay jxbrl / zrl
    classes = {
        "C_FALLBACK": [
            _section("J_PART_CAP", "星期一第3-4节", jxbrl="0", yxzrs="12"),
            _section("J_ZRL_CAP", "星期二第3-4节", jxbrl="", zrl="55", jxbrs="30"),
        ],
        "C_HIDDEN_IN_PART": [
            _section("J_ENROLLED", "星期三第5-6节", jxbrl="67", yxzrs="42", xqumc="宝山主区"),
        ],
    }
    rows = [
        {"kch_id": "C_FALLBACK", "jxb_id": "J_PART_CAP", "jxbrl": "80"},
    ]
    portal = _FixturePortal(node, classes, rows=rows)
    bridge = ShuPortalBridge(portal)

    search_res = bridge.search_courses("C_FALLBACK", max_courses=2)
    by_id = {c["jxb_id"]: c for c in search_res["classes"]}
    assert by_id["J_PART_CAP"]["capacity"] == 80
    assert by_id["J_ZRL_CAP"]["capacity"] == 55
    assert by_id["J_ZRL_CAP"]["ref_enrolled"] == 30

    # 2) Even if PartDisplay omits C_HIDDEN_IN_PART (already enrolled/preset), exact lookup queries JxbWithKch directly
    resolved = bridge.resolve_fresh_do_jxb_id("C_HIDDEN_IN_PART", "J_ENROLLED")
    assert resolved["capacity"] == 67
    assert resolved["ref_enrolled"] == 42
    assert resolved["campus"] == "宝山主区"


def test_visible_page_scan_parses_capacity_across_dom_variants(node):
    from shucoursehelper.shu_bridge import JS_SCAN_VISIBLE_PAGE

    dom_harness = r"""
    const jsCode = require('node:fs').readFileSync(0, 'utf8');
    const makeEl = (props = {}) => ({
      tagName: props.tagName || 'TD',
      textContent: props.textContent || '',
      innerText: props.innerText || props.textContent || '',
      value: props.value || '',
      id: props.id || '',
      getAttribute: () => '',
      closest: () => props.panel || null,
      querySelector: (sel) => (props.map && props.map[sel]) || null,
      querySelectorAll: (sel) => (props.allMap && props.allMap[sel]) || [],
    });

    // Row 1: .jxbrl is outside .rsxx and is an <input>
    const row1 = makeEl({
      id: 'tr_J1',
      panel: makeEl({ id: 'panel_K1', map: { '.kcmc a': makeEl({ textContent: '数据结构' }) } }),
      map: {
        '.kch_id': makeEl({ tagName: 'INPUT', value: 'K1' }),
        '.jxbmc': makeEl({ textContent: '数据结构-0010' }),
        '.jxbrs': makeEl({ textContent: '42' }),
        '.jxbrl': makeEl({ tagName: 'INPUT', value: '67' }),
      },
    });
    // Row 2: .rsxx has plain text "38/50" without child .jxbrs/.jxbrl spans
    const row2 = makeEl({
      id: 'tr_J2',
      panel: makeEl({ id: 'panel_K2', map: { '.kcmc a': makeEl({ textContent: '信息论' }) } }),
      map: {
        '.kch_id': makeEl({ textContent: 'K2' }),
        '.jxbmc': makeEl({ textContent: '信息论-0003' }),
        '.rsxx': makeEl({ textContent: '38 / 50' }),
      },
    });

    global.document = {
      getElementById: () => ({ value: '' }),
      querySelectorAll: (sel) => (sel === 'tr.body_tr' ? [row1, row2] : []),
    };
    process.stdout.write(eval(jsCode));
    """
    completed = subprocess.run(
        [node, "-e", dom_harness],
        input=JS_SCAN_VISIBLE_PAGE,
        capture_output=True,
        encoding="utf-8",
        check=True,
        timeout=5,
    )
    parsed = json.loads(completed.stdout)
    assert parsed["ok"] is True
    assert [(c["jxb_id"], c["ref_enrolled"], c["capacity"]) for c in parsed["classes"]] == [
        ("J1", 42, 67),
        ("J2", 38, 50),
    ]
