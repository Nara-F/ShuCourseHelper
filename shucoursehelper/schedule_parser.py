from __future__ import annotations

import re
from typing import Iterable

from .models import CourseClass, TimeSlot

WEEKDAY_MAP = {
    "一": 1,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "日": 7,
    "天": 7,
    "1": 1,
    "2": 2,
    "3": 3,
    "4": 4,
    "5": 5,
    "6": 6,
    "7": 7,
}

# Matches segments such as:
#   星期一第5-6节{1-16周}
#   星期三第5-6节{1-8周(单)}
#   星期四第9-11节{1-4周,6-10周}
#   周二第3-4节(1-16周)
#   星期五第5节{1-16周}
SCHEDULE_SEGMENT_PATTERN = (
    r"(?:星期|周)\s*([一二三四五六日天1-7])\s*第?\s*(\d{1,2})(?:\s*[-~—至]\s*(\d{1,2}))?\s*节?"
    r"(?:\s*(\{[^{}]+\}|\[[^\[\]]+\]"
    r"|\((?:[^()]|\([^()]*\))+\)|（(?:[^（）]|（[^（）]*）)+）))?"
)
_SEGMENT_RE = re.compile(SCHEDULE_SEGMENT_PATTERN)

_WEEK_PART_RE = re.compile(
    r"(\d{1,2})(?:\s*[-~—至]\s*(\d{1,2}))?\s*周?\s*(?:[(（]?\s*(单|双)\s*[)）]?)?"
)


def parse_weeks(week_text: str | None) -> tuple[int, ...]:
    """Parse SHU week expression like '1-16周', '1-16周(单)', '1-4周,6-10周', '5周'."""
    if not week_text or not week_text.strip():
        return tuple(range(1, 17))

    weeks: set[int] = set()
    parts = re.split(r"[,，、;；]+", week_text.strip())
    for part in parts:
        part = part.strip()
        if not part:
            continue
        m = _WEEK_PART_RE.search(part)
        if not m:
            continue
        start = int(m.group(1))
        end = int(m.group(2)) if m.group(2) else start
        parity = m.group(3)
        if start > end:
            start, end = end, start
        for w in range(max(1, start), min(30, end) + 1):
            if parity == "单" and w % 2 == 0:
                continue
            if parity == "双" and w % 2 == 1:
                continue
            weeks.add(w)

    return tuple(sorted(weeks)) if weeks else tuple(range(1, 17))


def parse_schedule(schedule_text: str | None) -> list[TimeSlot]:
    """Parse multi-line or semicolon-separated SHU schedule strings into TimeSlot objects."""
    if not schedule_text:
        return []

    normalized = (
        schedule_text.replace("<br/>", "\n")
        .replace("<br>", "\n")
        .replace("<BR>", "\n")
    )

    slots: list[TimeSlot] = []
    for match in _SEGMENT_RE.finditer(normalized):
        day = WEEKDAY_MAP.get(match.group(1))
        if not day:
            continue
        start_p = int(match.group(2))
        end_p = int(match.group(3)) if match.group(3) else start_p
        if start_p > end_p:
            start_p, end_p = end_p, start_p
        week_group = match.group(4)
        week_label = week_group[1:-1].strip() if week_group else "1-16周"
        weeks = parse_weeks(week_label)
        slots.append(
            TimeSlot(
                day=day,
                start_period=max(1, min(13, start_p)),
                end_period=max(1, min(13, end_p)),
                weeks=weeks,
                week_label=week_label,
                raw=match.group(0).strip(),
            )
        )
    return slots


def has_early_morning(schedule: str | Iterable[TimeSlot] | None) -> bool:
    """Return True if any scheduled slot overlaps morning periods 1-2 ('早八')."""
    if schedule is None:
        return False
    slots = parse_schedule(schedule) if isinstance(schedule, str) else schedule
    return any(slot.start_period <= 2 and slot.end_period >= 1 for slot in slots)


def slot_overlap_units(a: TimeSlot, b: TimeSlot) -> int:
    """Return overlapping (periods * weeks) count between two TimeSlots, or 0 if disjoint."""
    if a.day != b.day:
        return 0
    start_p = max(a.start_period, b.start_period)
    end_p = min(a.end_period, b.end_period)
    if start_p > end_p:
        return 0
    if a.weeks and b.weeks:
        week_count = len(set(a.weeks).intersection(b.weeks))
        if week_count == 0:
            return 0
    else:
        week_count = 16
    return (end_p - start_p + 1) * week_count


def slots_conflict(slots_a: Iterable[TimeSlot], slots_b: Iterable[TimeSlot]) -> bool:
    """Return True if any TimeSlot in slots_a overlaps with any TimeSlot in slots_b."""
    list_b = list(slots_b)
    for a in slots_a:
        for b in list_b:
            if a.overlaps(b):
                return True
    return False


def classes_conflict(a: CourseClass, b: CourseClass, slots_map: dict[str, list[TimeSlot]] | None = None) -> tuple[bool, list[str]]:
    """
    Determine whether two CourseClass entries conflict.
    Both same course code (kch_id) AND overlapping time slots count as conflict/overlap.
    Returns (is_conflict, reasons).
    """
    if a.jxb_id == b.jxb_id:
        return False, []

    reasons: list[str] = []
    if a.kch_id and b.kch_id and a.kch_id == b.kch_id:
        reasons.append("same_course")

    slots_a = slots_map[a.jxb_id] if (slots_map and a.jxb_id in slots_map) else parse_schedule(a.schedule_text)
    slots_b = slots_map[b.jxb_id] if (slots_map and b.jxb_id in slots_map) else parse_schedule(b.schedule_text)
    if slots_conflict(slots_a, slots_b):
        reasons.append("time_overlap")

    return bool(reasons), reasons
