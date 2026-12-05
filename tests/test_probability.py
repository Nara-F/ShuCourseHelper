import pytest

from shucoursehelper.models import Breakdown, CourseClass
from shucoursehelper.probability import compute_course_probability


def _make(cap: int, senior: int, preset: int, plan: int) -> CourseClass:
    return CourseClass(
        jxb_id="T1",
        kch_id="K1",
        kcmc="测试课",
        jxbmc="测试课-0001",
        capacity=cap,
        breakdown=Breakdown(
            preset_count=preset,
            senior_count=senior,
            plan_count=plan,
            total_real=preset + senior + plan,
        ),
    )


def test_exact_formula_normal_ratio():
    # (100 - 10 - 30) / 80 = 60 / 80 = 0.75
    res = compute_course_probability(_make(cap=100, senior=10, preset=30, plan=80))
    assert res.has_breakdown is True
    assert res.remaining_for_plan == 60
    assert res.p == pytest.approx(0.75)
    assert res.p_raw == pytest.approx(0.75)


def test_formula_clamped_at_one():
    # (135 - 6 - 20) / 22 = 109 / 22 > 1 => clamped to 1.0
    res = compute_course_probability(_make(cap=135, senior=6, preset=20, plan=22))
    assert res.p == pytest.approx(1.0)
    assert res.p_raw == pytest.approx(109 / 22)


def test_formula_zero_when_numerator_non_positive():
    # Real screenshot case: capacity=90, senior=13, preset=78, plan=16 => (90-13-78)/16 = -1/16 => 0.0
    res = compute_course_probability(_make(cap=90, senior=13, preset=78, plan=16))
    assert res.remaining_for_plan == -1
    assert res.p == 0.0


def test_formula_zero_denominator_with_remaining():
    res = compute_course_probability(_make(cap=90, senior=10, preset=20, plan=0))
    assert res.remaining_for_plan == 60
    assert res.p == 1.0


def test_missing_breakdown():
    c = CourseClass(jxb_id="T2", kch_id="K2", kcmc="无明细课", jxbmc="无明细课-01", capacity=80)
    res = compute_course_probability(c)
    assert res.has_breakdown is False
    assert res.p is None


@pytest.mark.parametrize(
    ("capacity", "preset", "senior", "expected"),
    [(100, 20, 30, 1), (100, 20, 80, 1), (100, 20, 160, 0.5),
     (20, 20, 1, 0), (20, 20, 0, 1), (10, 20, 0, 0), (10, 20, 5, 0)],
)
def test_manual_senior_uses_capacity_and_senior_enrollments(capacity, preset, senior, expected):
    course = _make(capacity, senior=senior, preset=preset, plan=300)
    course.breakdown.total_real = preset + senior + 300
    course.manual_senior = True

    result = compute_course_probability(course)

    assert result.p == pytest.approx(expected)
    assert result.to_dict()["tier"] == "senior"


def test_manual_senior_waits_for_breakdown():
    course = CourseClass(jxb_id="T2", kch_id="K2", kcmc="无明细课", jxbmc="无明细课-01", manual_senior=True)

    assert compute_course_probability(course).p is None


def test_zero_capacity_with_breakdown_treated_as_unfetched_quota():
    # Regression: capacity=0 from partial scan must not be treated as 0 seats -> 0.0%
    course = _make(cap=0, senior=0, preset=38, plan=2)
    res = compute_course_probability(course)
    assert res.has_breakdown is True
    assert res.p is None
    assert res.p_raw is None
    assert res.remaining_for_plan is None
    assert "(? - 0 - 38) / 2" in res.formula_text

    # Senior tier with missing capacity also waits for quota
    course.manual_senior = True
    senior_res = compute_course_probability(course)
    assert senior_res.p is None
    assert "(? - 38) / 0" in senior_res.formula_text

    # Manual preset still evaluates to 100% regardless of quota
    course.manual_senior = False
    course.manual_preset = True
    preset_res = compute_course_probability(course)
    assert preset_res.p == 1.0
