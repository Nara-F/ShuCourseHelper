import pytest

from shucoursehelper import recommender
from shucoursehelper.models import Breakdown, CourseClass, DesireLevel
from shucoursehelper.recommender import ArrangementStrategy, generate_arrangements


def _cls(
    jxb_id: str,
    kch_id: str,
    schedule: str,
    desire: str = DesireLevel.NORMAL.value,
    cap: int = 100,
    preset: int = 0,
    senior: int = 0,
    plan: int = 100,
) -> CourseClass:
    return CourseClass(
        jxb_id=jxb_id,
        kch_id=kch_id,
        kcmc=f"课_{kch_id}",
        jxbmc=f"课_{kch_id}-{jxb_id}",
        schedule_text=schedule,
        desire=desire,
        capacity=cap,
        breakdown=Breakdown(
            preset_count=preset,
            senior_count=senior,
            plan_count=plan,
            total_real=preset + senior + plan,
        ),
    )


def test_same_kch_mutually_exclusive_and_probability_sorted():
    # Two sections of same course K1 with different p (p=0.9 vs p=0.4), plus compatible K2
    k1_low = _cls("A1", "K1", "星期一第1-2节{1-16周}", desire="must", cap=100, preset=40, senior=20, plan=100)   # p=0.4
    k1_high = _cls("A2", "K1", "星期二第1-2节{1-16周}", desire="must", cap=100, preset=10, senior=0, plan=100)  # p=0.9
    k2 = _cls("B1", "K2", "星期三第1-2节{1-16周}", desire="normal", cap=100, preset=20, senior=0, plan=100)      # p=0.8

    arrs = generate_arrangements([k1_low, k1_high, k2])
    assert len(arrs) == 2
    # Never include both A1 and A2 in any arrangement
    for arr in arrs:
        assert not ({"A1", "A2"}.issubset({it.course.jxb_id for it in arr.items}))
        assert arr.total_count == 2
    # Higher probability arrangement ranks #1
    assert set(it.course.jxb_id for it in arrs[0].items) == {"A2", "B1"}
    assert arrs[0].joint_probability > arrs[1].joint_probability


def test_must_course_prioritized_over_more_optional_courses():
    # MUST course M1 conflicts with two OPTIONAL courses O1 and O2;
    # Ranking must prioritize MUST count first!
    m1 = _cls("M1", "KM", "星期一第1-4节{1-16周}", desire="must", cap=100, preset=20, senior=0, plan=100)       # p=0.8
    o1 = _cls("O1", "KO1", "星期一第1-2节{1-16周}", desire="optional", cap=100, preset=0, senior=0, plan=100)  # p=1.0
    o2 = _cls("O2", "KO2", "星期一第3-4节{1-16周}", desire="optional", cap=100, preset=0, senior=0, plan=100)  # p=1.0

    arrs = generate_arrangements([m1, o1, o2])
    assert len(arrs) == 2
    assert arrs[0].must_count == 1
    assert [it.course.jxb_id for it in arrs[0].items] == ["M1"]
    assert arrs[1].must_count == 0
    assert set(it.course.jxb_id for it in arrs[1].items) == {"O1", "O2"}


def test_maximality_guaranteed():
    # C3 does not conflict with anything; EVERY arrangement must include C3!
    c1 = _cls("C1", "K1", "星期一第1-2节{1-16周}", desire="normal")
    c2 = _cls("C2", "K2", "星期一第1-2节{1-16周}", desire="normal")
    c3 = _cls("C3", "K3", "星期五第5-6节{1-16周}", desire="optional")

    arrs = generate_arrangements([c1, c2, c3])
    assert len(arrs) == 2
    for arr in arrs:
        ids = {it.course.jxb_id for it in arr.items}
        assert "C3" in ids
        assert len(ids) == 2


@pytest.mark.parametrize(
    ("strategy", "best_ids", "stable_count"),
    [
        (ArrangementStrategy.BALANCED, {"M"}, 0),
        (ArrangementStrategy.JOINT_PROBABILITY, {"J"}, 1),
        (ArrangementStrategy.STABLE_COURSES, {"S1", "S2"}, 2),
    ],
)
def test_strategies_rank_before_limiting_results(strategy, best_ids, stable_count):
    courses = [
        _cls("M", "KM", "星期一第1-6节{1-16周}", desire="must", cap=60),
        _cls("J", "KJ", "星期一第1-6节{1-16周}", cap=96),
        _cls("S1", "KS1", "星期一第1-3节{1-16周}", cap=82),
        _cls("S2", "KS2", "星期一第4-6节{1-16周}", cap=80),
    ]

    [best] = generate_arrangements(courses, max_results=1, strategy=strategy)

    assert set(best.to_dict()["jxb_ids"]) == best_ids
    assert best.stable_count == stable_count


def test_stable_strategy_breaks_ties_by_expected_course_count():
    courses = [
        _cls("A1", "K1", "星期一第1-4节{1-16周}", cap=99),
        _cls("A2", "K1", "星期一第1-2节{1-16周}", cap=80),
        _cls("B", "K2", "星期一第3-4节{1-16周}", cap=79),
    ]

    best, other = generate_arrangements(courses, strategy=ArrangementStrategy.STABLE_COURSES)

    assert best.to_dict()["jxb_ids"] == ["A2", "B"]
    assert best.stable_count == other.stable_count == 1
    assert best.expected_courses == pytest.approx(1.59)


def test_joint_strategy_searches_past_arrangements_with_more_must_courses():
    courses = [
        _cls(f"A{i}", "KA", "星期一第1-2节{1-16周}", desire="must", cap=94)
        for i in range(3)
    ] + [
        _cls(f"B{i}", "KB", "星期一第3-4节{1-16周}", desire="must", cap=94)
        for i in range(3)
    ]
    courses.append(_cls("J", "KJ", "星期一第1-4节{1-16周}", cap=90))

    [best] = generate_arrangements(courses, max_results=1, strategy=ArrangementStrategy.JOINT_PROBABILITY)

    assert best.to_dict()["jxb_ids"] == ["J"]


def test_native_search_preserves_ranking_and_node_budget_across_mask_words(monkeypatch):
    native = pytest.importorskip("shucoursehelper._recommender_native")
    courses = [_cls(f"J{i}", f"K{i}", "") for i in range(70)]
    courses[0].schedule_text = courses[64].schedule_text = "星期一第1-2节{1-16周}"
    courses[1].kch_id = courses[65].kch_id
    courses[2].schedule_text = courses[66].schedule_text = "星期二第1-2节{1-16周}"
    courses[2].manual_preset = True
    courses[66].breakdown = None
    courses[68].desire = "must"

    for strategy in ArrangementStrategy:
        for budget in (0, 70, 120, 120_000):
            monkeypatch.setattr(recommender, "_native_search", None)
            python_results = generate_arrangements(courses, max_search_nodes=budget, strategy=strategy)
            monkeypatch.setattr(recommender, "_native_search", native.search)
            native_results = generate_arrangements(courses, max_search_nodes=budget, strategy=strategy)
            assert native_results == python_results

        assert len(native_results) == 8
        assert native_results[0].total_count == 67
