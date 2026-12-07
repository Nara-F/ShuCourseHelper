import sqlite3
from pathlib import Path
from unittest.mock import Mock

import pytest

from shucoursehelper.api import HelperAPI
from shucoursehelper.models import Breakdown, CourseClass
from shucoursehelper.storage import CourseStorage


class _FakeBridge:
    def __init__(self, selected):
        self.selected = list(selected)
        self.dropped = []
        self.enrolled = []
        self.drop_attempts = 0

    def fetch_selected_courses(self):
        return list(self.selected)

    def resolve_fresh_do_jxb_id(self, kch_id, jxb_id):
        return {"do_jxb_id": f"FRESH_{jxb_id}", "kklxdm": "01", "xkkz_id": "XKKZ1", "cxbj": "0", "xxkbj": "0"}

    def drop_course(self, kch_id, do_jxb_id):
        self.drop_attempts += 1
        # Simulate transient busy error on first attempt to test high-availability retry
        if self.drop_attempts == 1:
            return {"ok": False, "transient": True, "code": "2", "msg": "服务器繁忙"}
        self.dropped.append((kch_id, do_jxb_id))
        self.selected = [s for s in self.selected if s["do_jxb_id"] != do_jxb_id]
        return {"ok": True, "transient": False, "code": "1", "msg": "退课成功"}

    def enroll_course(self, **kwargs):
        self.enrolled.append(kwargs)
        self.selected.append({"kch_id": kwargs["kch_id"], "jxb_id": kwargs["do_jxb_id"], "do_jxb_id": kwargs["do_jxb_id"]})
        return {"ok": True, "transient": False, "flag": "1", "msg": "选课成功"}

    def reload_portal(self):
        pass


def test_storage_and_round2_mode(tmp_path: Path):
    storage = CourseStorage(tmp_path / "test.sqlite3")
    api = HelperAPI(storage=storage)

    res = api.load_demo_data()
    assert res["ok"] is True
    assert res["state"]["mode"] == "round1"
    assert len(res["state"]["courses"]) == 6
    assert len(res["state"]["arrangements"]) > 0

    # Round 2 has its own isolated course pool (starts empty, does not inherit Round 1 imports)
    r2_empty = api.set_mode("round2")
    assert r2_empty["mode"] == "round2"
    assert r2_empty["courses"] == []
    assert r2_empty["arrangements"] == []

    # Loading demo data in Round 2 populates only Round 2; full non-enrolled demo classes are skipped,
    # and arrangements are sorted strictly by selectable course count descending (default 100%).
    r2 = api.load_demo_data()["state"]
    assert r2["mode"] == "round2"
    assert len(r2["courses"]) == 6
    assert r2["round2_skipped_full_count"] == 2
    assert len(r2["arrangements"]) == 2
    assert [a["total_count"] for a in r2["arrangements"]] == [3, 2]
    assert all(a["joint_percent"] == 100.0 for a in r2["arrangements"])

    # Clearing Round 2 must not affect Round 1 courses
    cleared = api.clear_courses()
    assert cleared["ok"] is True
    assert cleared["state"]["courses"] == []
    r1_back = api.set_mode("round1")
    assert len(r1_back["courses"]) == 6


def test_arrangement_strategy_persists_and_survives_round2(tmp_path: Path):
    db = tmp_path / "strategy.sqlite3"
    api = HelperAPI(storage=CourseStorage(db))
    assert api.load_demo_data()["state"]["arrangement_strategy"] == "balanced"

    state = api.set_arrangement_strategy("stable_courses")
    assert state["stable_probability_percent"] == 80
    assert state["arrangements"] == sorted(
        state["arrangements"],
        key=lambda arr: (arr["stable_count"], arr["expected_courses"]),
        reverse=True,
    )
    with pytest.raises(ValueError, match="未知的排列策略"):
        api.set_arrangement_strategy("unknown")

    reopened = HelperAPI(storage=CourseStorage(db))
    round2_empty = reopened.set_mode("round2")
    assert round2_empty["arrangement_strategy"] == "stable_courses"
    assert round2_empty["courses"] == []
    round2 = reopened.load_demo_data()["state"]
    assert [a["total_count"] for a in round2["arrangements"]] == [3, 2]
    assert reopened.set_mode("round1")["arrangements"] == state["arrangements"]


def test_manual_preset_persists_per_class_and_updates_recommendations(tmp_path: Path):
    db = tmp_path / "preset.sqlite3"
    api = HelperAPI(storage=CourseStorage(db))
    full = {
        "jxb_id": "A", "kch_id": "K1", "kcmc": "测试课程", "capacity": 10,
        "breakdown": {"preset_count": 10, "plan_count": 3},
    }
    sibling = {"jxb_id": "B", "kch_id": "K1", "kcmc": "测试课程"}
    initial = api.import_courses([full, sibling])["state"]
    assert initial["arrangements"][0]["jxb_ids"] == ["B"]

    marked = api.update_manual_preset("A", True)["state"]
    by_id = {course["jxb_id"]: course for course in marked["courses"]}
    assert by_id["A"]["manual_preset"] is True
    assert by_id["A"]["probability"]["p_percent"] == 100.0
    assert by_id["A"]["probability"]["remaining_for_plan"] == 0
    assert by_id["B"]["manual_preset"] is False
    assert marked["arrangements"][0]["jxb_ids"] == ["A"]
    assert marked["arrangements"][0]["joint_percent"] == 100.0

    api.import_courses([full])
    api.import_courses([{**sibling, "manual_preset": True}])
    reopened = HelperAPI(storage=CourseStorage(db))
    persisted = {course["jxb_id"]: course for course in reopened.get_app_state()["courses"]}
    assert persisted["A"]["manual_preset"] is True
    assert persisted["B"]["probability"]["p_percent"] == 100.0
    assert persisted["B"]["probability"]["has_breakdown"] is False

    unmarked = reopened.update_manual_preset("A", False)["state"]
    by_id = {course["jxb_id"]: course for course in unmarked["courses"]}
    assert by_id["A"]["manual_preset"] is False
    assert by_id["A"]["probability"]["p_percent"] == 0.0
    assert by_id["B"]["manual_preset"] is True
    assert reopened.update_manual_preset("unknown", True)["ok"] is False


def test_manual_preset_column_migrates_existing_rows(tmp_path: Path):
    db = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE courses (jxb_id TEXT PRIMARY KEY)")
        conn.execute("INSERT INTO courses (jxb_id) VALUES ('LEGACY')")

    CourseStorage(db)
    CourseStorage(db)
    with sqlite3.connect(db) as conn:
        row = conn.execute("SELECT jxb_id, manual_preset, manual_senior FROM courses").fetchone()
    assert row == ("LEGACY", 0, 0)


def test_senior_tier_persists_across_reimports_and_reranks_arrangements(tmp_path: Path):
    db = tmp_path / "senior.sqlite3"
    api = HelperAPI(storage=CourseStorage(db))
    senior_candidate = {
        "jxb_id": "A", "kch_id": "K1", "capacity": 70,
        "breakdown": {"preset_count": 30, "senior_count": 80, "plan_count": 100},
    }
    alternative = {"jxb_id": "B", "kch_id": "K1", "capacity": 40, "breakdown": {"plan_count": 100}}
    initial = api.import_courses([senior_candidate, alternative])["state"]
    assert initial["arrangements"][0]["jxb_ids"] == ["B"]

    senior = api.update_probability_tier("A", "senior")["state"]
    assert senior["arrangements"][0]["jxb_ids"] == ["A"]
    assert senior["arrangements"][0]["joint_probability"] == pytest.approx(0.5)
    assert api.update_probability_tier("A", "unknown")["ok"] is False

    reopened = HelperAPI(storage=CourseStorage(db))
    refreshed = reopened.import_courses([senior_candidate])["state"]
    assert refreshed["arrangements"][0]["courses"][0]["manual_senior"] is True
    assert refreshed["arrangements"][0]["courses"][0]["probability"]["tier"] == "senior"

    preset = reopened.update_probability_tier("A", "preset")["state"]["arrangements"][0]["courses"][0]
    assert preset["manual_senior"] is False
    assert preset["probability"]["p"] == 1
    restored = reopened.update_probability_tier("A", "plan")["state"]
    assert restored["arrangements"][0]["jxb_ids"] == ["B"]

    manual = reopened.import_courses([{**senior_candidate, "manual_senior": True}])["state"]
    assert manual["arrangements"][0]["courses"][0]["probability"]["p"] == pytest.approx(0.5)


def test_embedded_portal_can_reopen_after_native_back(tmp_path: Path):
    class PortalPane:
        visible = False
        fail_show = False

        def show(self):
            if self.fail_show:
                raise RuntimeError("Portal pane could not be shown")
            self.visible = True

        def hide(self):
            self.visible = False

        def evaluate_js(self, _script):
            return "{}"

    portal = PortalPane()
    api = HelperAPI(storage=CourseStorage(tmp_path / "portal.sqlite3"), portal=portal)

    assert api.get_app_state()["portal_visible"] is False
    portal.fail_show = True
    assert api.toggle_portal_window() == {"ok": False, "error": "Portal pane could not be shown"}
    assert api.get_app_state()["portal_visible"] is False

    portal.fail_show = False
    assert api.toggle_portal_window() == {"ok": True, "portal_visible": True}
    assert api.get_portal_status()["portal_visible"] is True

    # The native back button switches the pane without calling a pywebview API method.
    portal.hide()
    assert api.get_app_state()["portal_visible"] is False
    assert api.get_portal_status()["portal_visible"] is False
    assert api.toggle_portal_window() == {"ok": True, "portal_visible": True}
    assert api.toggle_portal_window() == {"ok": True, "portal_visible": False}


def test_one_click_apply_diff_and_retry(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("shucoursehelper.api.time.sleep", lambda _: None)
    storage = CourseStorage(tmp_path / "apply.sqlite3")
    c_keep = CourseClass(
        jxb_id="J_KEEP",
        kch_id="K_KEEP",
        kcmc="已选保留课",
        jxbmc="已选保留课-01",
        schedule_text="星期四第1-2节{1-16周}",
        desire="must",
        source="live_search",
        capacity=100,
        breakdown=Breakdown(plan_count=50, total_real=50),
    )
    c_new_same_kch = CourseClass(
        jxb_id="J_K1_NEW",
        kch_id="K1",
        kcmc="换班课",
        jxbmc="换班课-02",
        schedule_text="星期一第1-2节{1-16周}",
        desire="must",
        source="live_search",
        capacity=100,
        breakdown=Breakdown(plan_count=50, total_real=50),
    )
    c_new_time_conf = CourseClass(
        jxb_id="J_K2",
        kch_id="K2",
        kcmc="新课",
        jxbmc="新课-01",
        schedule_text="星期二第3-4节{1-16周}",
        desire="normal",
        source="live_search",
        capacity=100,
        breakdown=Breakdown(plan_count=50, total_real=50),
    )
    for c in (c_keep, c_new_same_kch, c_new_time_conf):
        storage.upsert_course(c)

    live_selected = [
        {"jxb_id": "J_KEEP", "do_jxb_id": "J_KEEP", "kch_id": "K_KEEP", "jxbmc": "已选保留课-01", "schedule_text": "星期四第1-2节{1-16周}", "is_preset": False},
        {"jxb_id": "J_K1_OLD", "do_jxb_id": "J_K1_OLD", "kch_id": "K1", "jxbmc": "换班课-01", "schedule_text": "星期五第9-11节{1-16周}", "is_preset": True},
        {"jxb_id": "J_CONFLICT", "do_jxb_id": "J_CONFLICT", "kch_id": "K_OTHER", "jxbmc": "冲突旧课-01", "schedule_text": "星期二第3-4节{1-16周}", "is_preset": False},
    ]

    api = HelperAPI(storage=storage)
    fake = _FakeBridge(live_selected)
    api.bridge = fake

    target_ids = ["J_KEEP", "J_K1_NEW", "J_K2"]
    preview = api.preview_apply_arrangement(target_ids)
    assert preview["ok"] is True
    plan = preview["plan"]
    assert len(plan["keep"]) == 1
    assert {d["jxb_id"] for d in plan["to_drop"]} == {"J_K1_OLD", "J_CONFLICT"}
    assert plan["has_preset_drop"] is True
    assert [e["jxb_id"] for e in plan["to_enroll"]] == ["J_K1_NEW", "J_K2"]

    # A validation error on a different preview does not discard this confirmation.
    assert api.preview_apply_arrangement(["missing"])["ok"] is False
    exec_res = api.execute_apply_arrangement(target_ids, delay_ms=600, preview_token=preview["preview_token"])
    assert exec_res["ok"] is True
    assert exec_res["kept_total"] == 1
    assert exec_res["drop_total"] == 2
    assert exec_res["drop_failures"] == 0
    assert exec_res["enroll_total"] == 2
    assert exec_res["enroll_failures"] == 0
    # Verify retry worked on first transient drop failure
    assert fake.drop_attempts == 3
    # Verify fresh do_jxb_id was resolved before enrolling
    assert fake.enrolled[0]["do_jxb_id"] == "FRESH_J_K1_NEW"
    replay = api.execute_apply_arrangement(target_ids, preview_token=preview["preview_token"])
    assert replay["preview_required"] is True
    assert fake.drop_attempts == 3
    assert len(fake.enrolled) == 2


def test_one_click_apply_rejects_offline_manual_class(tmp_path: Path):
    storage = CourseStorage(tmp_path / "manual.sqlite3")
    api = HelperAPI(storage=storage)
    fake = _FakeBridge([{"jxb_id": "J_OLD", "do_jxb_id": "J_OLD", "kch_id": "K1"}])
    api.bridge = fake

    imported = api.import_courses([{"kch_id": "K1", "kcmc": "手动课程", "source": "manual"}])
    target_ids = imported["state"]["arrangements"][0]["jxb_ids"]
    assert target_ids[0].startswith("MANUAL_")
    preview = api.preview_apply_arrangement(target_ids)
    assert preview["ok"] is False
    assert "手动录入" in preview["error"]

    result = api.execute_apply_arrangement(target_ids)
    assert result["ok"] is False
    assert fake.drop_attempts == 0
    assert not fake.enrolled


def test_one_click_apply_keeps_identical_schedule_without_extra_requests(tmp_path: Path):
    storage = CourseStorage(tmp_path / "unchanged.sqlite3")
    storage.upsert_course(CourseClass("J1", "K1", "课程", "课程-01", source="live_search"))
    selected = [{"jxb_id": "J1", "kch_id": "K1"}]
    api = HelperAPI(storage)
    bridge = Mock()
    bridge.fetch_selected_courses.return_value = selected
    api.bridge = bridge

    preview = api.preview_apply_arrangement(["J1"])
    result = api.execute_apply_arrangement(["J1"], preview_token=preview["preview_token"])
    assert result["ok"] and result["kept_total"] == 1
    assert result["final_selected"] == selected
    assert bridge.fetch_selected_courses.call_count == 2  # Preview and confirmation.
    bridge.reload_portal.assert_not_called()
    bridge.drop_course.assert_not_called()
    bridge.enroll_course.assert_not_called()


@pytest.mark.parametrize("change", ["added_drop", "preset_status", "manual_target"])
def test_one_click_apply_requires_a_fresh_confirmation(tmp_path: Path, change: str, monkeypatch):
    monkeypatch.setattr("shucoursehelper.api.time.sleep", lambda _: None)
    storage = CourseStorage(tmp_path / "stale.sqlite3")
    target = CourseClass(jxb_id="J_NEW", kch_id="K1", kcmc="新课", jxbmc="新课-01", source="live_search")
    storage.upsert_course(target)
    old_class = {"jxb_id": "J_OLD", "do_jxb_id": "J_OLD", "kch_id": "K1", "is_preset": False}
    fake = _FakeBridge([old_class] if change == "preset_status" else [])
    api = HelperAPI(storage=storage)
    api.bridge = fake

    preview = api.preview_apply_arrangement([target.jxb_id])
    assert preview["ok"] is True
    assert preview["plan"]["has_preset_drop"] is False
    if change == "added_drop":
        fake.selected.append({**old_class, "is_preset": True})
    elif change == "preset_status":
        old_class["is_preset"] = True
    else:
        target.source = "manual"
        storage.upsert_course(target)

    result = api.execute_apply_arrangement([target.jxb_id], preview_token=preview["preview_token"])
    assert result["ok"] is False
    assert result["preview_required"] is True
    assert fake.drop_attempts == 0
    assert not fake.enrolled


def test_reimport_with_zero_capacity_preserves_existing_quota_and_metadata(tmp_path: Path):
    storage = CourseStorage(tmp_path / "preserve_cap.sqlite3")
    api = HelperAPI(storage=storage)

    api.import_courses(
        [
            {
                "jxb_id": "J_DS_10",
                "kch_id": "JBK1235005",
                "kcmc": "数据结构",
                "jxbmc": "数据结构-0010",
                "credits": 5.0,
                "teacher": "李老师",
                "campus": "宝山主区",
                "college": "计算机工程与科学学院",
                "remark": "备注信息",
                "teaching_mode": "--",
                "capacity": 67,
                "ref_enrolled": 42,
                "source": "live_search",
                "breakdown": {"preset_count": 38, "plan_count": 2, "senior_count": 0, "total_real": 40},
            }
        ]
    )

    # Simulate partial re-import from ChoosedDisplay / page_scan where capacity & campus are missing
    state = api.import_courses(
        [
            {
                "jxb_id": "J_DS_10",
                "kch_id": "JBK1235005",
                "kcmc": "数据结构",
                "jxbmc": "数据结构-0010",
                "capacity": 0,
                "ref_enrolled": 0,
                "campus": "",
                "college": "",
                "source": "page_scan",
            }
        ]
    )["state"]

    [saved] = state["courses"]
    assert saved["capacity"] == 67
    assert saved["ref_enrolled"] == 42
    assert saved["campus"] == "宝山主区"
    assert saved["college"] == "计算机工程与科学学院"
    assert saved["remark"] == "备注信息"
    assert saved["probability"]["p_percent"] == 100.0


def test_fetch_selected_and_refresh_pool_backfill_zero_capacity(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("shucoursehelper.api.time.sleep", lambda _: None)
    storage = CourseStorage(tmp_path / "backfill_cap.sqlite3")
    api = HelperAPI(storage=storage)
    bridge = Mock()
    bridge.fetch_selected_courses.return_value = [
        {
            "jxb_id": "J_PRESET",
            "kch_id": "GBK2000006",
            "kcmc": "毛概",
            "jxbmc": "毛概-0009",
            "schedule_text": "星期一第1-2节{1-16周}",
            "capacity": 0,
            "ref_enrolled": 0,
            "is_preset": True,
        }
    ]
    bridge.fetch_course_classes_by_code.return_value = {
        "J_PRESET": {
            "jxb_id": "J_PRESET",
            "do_jxb_id": "DO_PRESET",
            "kch_id": "GBK2000006",
            "capacity": 135,
            "ref_enrolled": 131,
            "campus": "宝山主区",
            "college": "马克思主义学院",
        }
    }
    bridge.fetch_breakdown.return_value = {
        "preset_count": 111,
        "plan_count": 46,
        "senior_count": 8,
        "other_count": 2,
        "total_real": 167,
        "my_tier": "培养方案已选人数",
    }
    api.bridge = bridge

    selected_res = api.fetch_live_selected(fetch_breakdowns=True)
    assert selected_res["ok"] is True
    [cand] = selected_res["selected"]
    assert cand["capacity"] == 135
    assert cand["ref_enrolled"] == 131
    assert cand["campus"] == "宝山主区"
    assert cand["is_preset"] is True
    assert cand["probability"]["p"] == pytest.approx((135 - 8 - 111) / 46, abs=1e-5)

    # Also verify refresh_pool_breakdowns repairs an already-stored capacity=0 course
    storage.upsert_course(
        CourseClass(
            jxb_id="J_LEGACY_ZERO",
            kch_id="GBK2000006",
            kcmc="毛概",
            jxbmc="毛概-0009",
            capacity=0,
            source="page_scan",
        )
    )
    bridge.fetch_course_classes_by_code.return_value = {
        "J_LEGACY_ZERO": {
            "jxb_id": "J_LEGACY_ZERO",
            "capacity": 135,
            "ref_enrolled": 131,
            "campus": "宝山主区",
        }
    }
    refreshed = api.refresh_pool_breakdowns()
    assert refreshed["ok"] is True
    assert refreshed["updated"] == 1
    [repaired] = refreshed["state"]["courses"]
    assert repaired["capacity"] == 135
    assert repaired["campus"] == "宝山主区"
    assert repaired["probability"]["p"] == pytest.approx((135 - 8 - 111) / 46, abs=1e-5)


def test_legacy_db_migrates_courses_to_round1_pool_and_supports_same_jxb_in_both_rounds(tmp_path: Path):
    db = tmp_path / "legacy_round_split.sqlite3"
    with sqlite3.connect(db) as conn:
        conn.execute(
            """
            CREATE TABLE courses (
                jxb_id TEXT PRIMARY KEY,
                do_jxb_id TEXT DEFAULT '',
                kch_id TEXT NOT NULL,
                kcmc TEXT NOT NULL,
                jxbmc TEXT NOT NULL,
                desire TEXT NOT NULL DEFAULT 'normal',
                capacity INTEGER DEFAULT 0,
                ref_enrolled INTEGER DEFAULT 0
            )
            """
        )
        conn.execute(
            "INSERT INTO courses (jxb_id, do_jxb_id, kch_id, kcmc, jxbmc, desire, capacity, ref_enrolled) "
            "VALUES ('SHARED_1', 'DO_1', 'K1', '高等数学', '高等数学-01', 'must', 60, 72)"
        )

    storage = CourseStorage(db)
    r1_courses = storage.list_courses(round_mode="round1")
    r2_courses = storage.list_courses(round_mode="round2")
    assert [c.jxb_id for c in r1_courses] == ["SHARED_1"]
    assert r1_courses[0].desire == "must"
    assert r1_courses[0].ref_enrolled == 72
    assert r2_courses == []

    # Same jxb_id imported as enrolled in Round 2 stays independent and clamps over-capacity
    storage.upsert_course(
        CourseClass(
            jxb_id="SHARED_1",
            do_jxb_id="DO_1",
            kch_id="K1",
            kcmc="高等数学",
            jxbmc="高等数学-01",
            desire="normal",
            capacity=60,
            ref_enrolled=72,
            is_enrolled=True,
        ),
        round_mode="round2",
    )
    r1_after = storage.get_course("SHARED_1", round_mode="round1")
    r2_after = storage.get_course("SHARED_1", round_mode="round2")
    assert r1_after is not None and r1_after.desire == "must" and r1_after.is_enrolled is False
    assert r1_after.ref_enrolled == 72
    assert r2_after is not None and r2_after.desire == "normal" and r2_after.is_enrolled is True
    assert r2_after.ref_enrolled == 60
    assert r2_after.is_full is False


def test_round1_import_selected_courses_fetches_breakdowns_and_exposes_three_strategies(tmp_path: Path):
    storage = CourseStorage(tmp_path / "r1_selected.sqlite3")
    api = HelperAPI(storage)
    assert api.get_app_state()["mode"] == "round1"

    bridge = Mock()
    bridge.fetch_selected_courses.return_value = [
        {
            "jxb_id": "R1_EN_1",
            "do_jxb_id": "DO_EN_1",
            "kch_id": "K_EN_1",
            "kcmc": "高等数学",
            "jxbmc": "高等数学-01",
            "credits": 4.0,
            "schedule_text": "星期一第1-2节{1-16周}",
            "capacity": 100,
            "ref_enrolled": 115,
        },
        {
            "jxb_id": "R1_EN_2",
            "do_jxb_id": "DO_EN_2",
            "kch_id": "K_EN_2",
            "kcmc": "大学英语",
            "jxbmc": "大学英语-01",
            "credits": 3.0,
            "schedule_text": "星期三第3-4节{1-16周}",
            "capacity": 80,
            "ref_enrolled": 70,
        },
    ]
    bridge.fetch_breakdown.side_effect = lambda kch, jxb: {
        "preset_count": 20,
        "plan_count": 80 if jxb == "R1_EN_1" else 50,
        "senior_count": 0,
        "other_count": 0,
        "total_real": 100 if jxb == "R1_EN_1" else 70,
        "my_tier": "培养方案已选人数",
    }
    api.bridge = bridge

    res = api.import_selected_courses(delay_ms=200)
    assert res["ok"] is True
    assert res["mode"] == "round1"
    assert res["imported"] == 2
    state = res["state"]
    assert state["selected_count"] == 2
    assert state["selected_synced_at"] != ""
    by_id = {c["jxb_id"]: c for c in state["courses"]}
    assert by_id["R1_EN_1"]["is_enrolled"] is True
    assert by_id["R1_EN_1"]["ref_enrolled"] == 115  # Round 1 keeps real reference headcount
    assert by_id["R1_EN_1"]["breakdown"] is not None
    assert by_id["R1_EN_1"]["probability"]["p_percent"] == 100.0
    assert by_id["R1_EN_2"]["is_enrolled"] is True
    assert by_id["R1_EN_2"]["breakdown"] is not None

    # All 3 Round 1 strategies are exposed for cross-strategy diff
    by_strat = state["arrangements_by_strategy"]
    assert set(by_strat.keys()) == {"balanced", "joint_probability", "stable_courses"}
    assert len(by_strat["balanced"]) >= 1
    assert len(by_strat["joint_probability"]) >= 1
    assert len(by_strat["stable_courses"]) >= 1

    # Round 2 pool remains completely isolated and empty
    r2_state = api.set_mode("round2")
    assert r2_state["courses"] == []
    assert r2_state["selected_count"] == 0
