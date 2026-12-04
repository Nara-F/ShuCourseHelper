from shucoursehelper.models import CourseClass
from shucoursehelper.schedule_parser import (
    classes_conflict,
    has_early_morning,
    parse_schedule,
    slot_overlap_units,
    slots_conflict,
)


def test_parse_shu_multiline_schedule():
    text = "星期一第5-6节{1-16周}\n星期三第5-6节{1-8周}"
    slots = parse_schedule(text)
    assert len(slots) == 2
    assert slots[0].day == 1
    assert (slots[0].start_period, slots[0].end_period) == (5, 6)
    assert slots[0].weeks == tuple(range(1, 17))
    assert slots[1].day == 3
    assert slots[1].weeks == tuple(range(1, 9))


def test_parse_odd_even_and_split_weeks():
    odd = parse_schedule("星期二第3-4节{1-16周(单)}")
    even = parse_schedule("星期二第3-4节{2-16周(双)}")
    assert not slots_conflict(odd, even)

    first_half = parse_schedule("星期五第1-2节{1-8周}")
    second_half = parse_schedule("星期五第1-2节{9-16周}")
    assert not slots_conflict(first_half, second_half)

    overlapping = parse_schedule("星期五第2-3节{5-12周}")
    assert slots_conflict(first_half, overlapping)
    assert slots_conflict(second_half, overlapping)


def test_parse_multiple_ranges_with_nested_parity_markers():
    week_label = "1-4周(单),6-10周（双）"
    for opening, closing in ("{}", "[]", "()", "（）"):
        text = f"星期二第3-4节{opening}{week_label}{closing}"
        slots = parse_schedule(text)
        assert len(slots) == 1
        assert slots[0].week_label == week_label
        assert slots[0].raw == text
        assert slots[0].weeks == (1, 3, 6, 8, 10)
        assert slots_conflict(slots, parse_schedule("星期二第3节{8周}"))
        assert not slots_conflict(slots, parse_schedule("星期二第3节{7周}"))


def test_semicolons_split_week_ranges_and_schedule_segments():
    slots = parse_schedule("星期二第3-4节{1-2周；6周;9周}；星期五第1节{2周}")
    assert [(slot.day, slot.weeks) for slot in slots] == [
        (2, (1, 2, 6, 9)),
        (5, (2,)),
    ]


def test_same_course_code_counts_as_conflict():
    c1 = CourseClass(
        jxb_id="J1",
        kch_id="GBK2000006",
        kcmc="毛概",
        jxbmc="毛概-0001",
        schedule_text="星期一第1-2节{1-16周}",
    )
    c2 = CourseClass(
        jxb_id="J2",
        kch_id="GBK2000006",
        kcmc="毛概",
        jxbmc="毛概-0002",
        schedule_text="星期四第9-11节{1-16周}",
    )
    is_conf, reasons = classes_conflict(c1, c2)
    assert is_conf is True
    assert reasons == ["same_course"]


def test_both_same_course_and_time_overlap():
    c1 = CourseClass(
        jxb_id="J1",
        kch_id="GBK2000006",
        kcmc="毛概",
        jxbmc="毛概-0001",
        schedule_text="星期一第9-11节{1-16周}",
    )
    c2 = CourseClass(
        jxb_id="J2",
        kch_id="GBK2000006",
        kcmc="毛概",
        jxbmc="毛概-0002",
        schedule_text="星期一第9-11节{1-16周}",
    )
    is_conf, reasons = classes_conflict(c1, c2)
    assert is_conf is True
    assert "same_course" in reasons
    assert "time_overlap" in reasons


def test_has_early_morning_detects_periods_one_and_two():
    assert has_early_morning("星期一第1-2节{1-16周}") is True
    assert has_early_morning("星期五第2-4节{1-16周}") is True
    assert has_early_morning("星期二第3-4节{1-16周}\n星期四第1-2节{1-16周}") is True
    assert has_early_morning("星期一第4-2节{1-16周}") is True
    assert has_early_morning("星期一第3-4节{1-16周}\n星期三第5-6节{1-16周}") is False
    assert has_early_morning("待安排") is False
    assert has_early_morning(None) is False


def test_slot_overlap_units_counts_period_week_product():
    [full] = parse_schedule("星期一第1-2节{1-16周}")
    [half] = parse_schedule("星期一第2-3节{1-8周}")
    [other_day] = parse_schedule("星期二第1-2节{1-16周}")
    assert slot_overlap_units(full, half) == 8  # Period 2 * 8 weeks
    assert slot_overlap_units(full, full) == 32  # 2 periods * 16 weeks
    assert slot_overlap_units(full, other_day) == 0
