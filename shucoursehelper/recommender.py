from __future__ import annotations

import heapq
import math
import sys
from dataclasses import dataclass
from enum import Enum
from typing import Any

from .models import CourseClass, DesireLevel, TimeSlot
from .probability import ProbabilityResult, compute_course_probability
from .schedule_parser import parse_schedule, slots_conflict

try:
    from ._recommender_native import search as _native_search
except ImportError:
    _native_search = None

UNFETCHED_FALLBACK_P = 0.5
STABLE_COURSE_PROBABILITY = 0.8


class ArrangementStrategy(str, Enum):
    BALANCED = "balanced"
    JOINT_PROBABILITY = "joint_probability"
    STABLE_COURSES = "stable_courses"
    COURSE_COUNT = "course_count"


def _round2_default_probability(course: CourseClass) -> ProbabilityResult:
    return ProbabilityResult(
        p=1.0,
        p_raw=None,
        remaining_for_plan=course.remaining_seats,
        total_quota=max(0, int(course.capacity or 0)),
        senior_count=None,
        preset_count=None,
        plan_count=None,
        has_breakdown=True,
        formula_text="二轮选课不计算概率（默认 100%）",
        note="",
        tier=course.probability_tier,
    )


@dataclass
class ArrangementItem:
    course: CourseClass
    prob: ProbabilityResult

    def effective_p(self) -> float:
        return self.prob.p if self.prob.p is not None else UNFETCHED_FALLBACK_P


@dataclass
class Arrangement:
    rank: int
    items: list[ArrangementItem]
    must_count: int
    normal_count: int
    optional_count: int
    total_count: int
    total_credits: float
    joint_probability: float        # Product of all course probabilities
    must_probability: float         # Product of MUST course probabilities
    avg_probability: float          # Mean probability across included courses
    expected_courses: float         # Sum of probabilities (expected enrolled count)
    stable_count: int
    has_unfetched: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "rank": self.rank,
            "jxb_ids": [it.course.jxb_id for it in self.items],
            "kch_ids": [it.course.kch_id for it in self.items],
            "must_count": self.must_count,
            "normal_count": self.normal_count,
            "optional_count": self.optional_count,
            "total_count": self.total_count,
            "total_credits": round(self.total_credits, 1),
            "joint_probability": round(self.joint_probability, 6),
            "joint_percent": round(self.joint_probability * 100.0, 1),
            "must_probability": round(self.must_probability, 6),
            "must_percent": round(self.must_probability * 100.0, 1),
            "avg_probability": round(self.avg_probability, 6),
            "avg_percent": round(self.avg_probability * 100.0, 1),
            "expected_courses": round(self.expected_courses, 2),
            "stable_count": self.stable_count,
            "has_unfetched": self.has_unfetched,
            "courses": [
                {
                    **it.course.to_dict(),
                    "probability": it.prob.to_dict(),
                }
                for it in self.items
            ],
        }


def _search_python(
    groups: list[list[int]],
    conflict_mask: list[int],
    must_flags: list[bool],
    max_results: int,
    max_search_nodes: int,
) -> list[list[int]]:
    bits = [1 << i for i in range(len(must_flags))]
    num_groups = len(groups)
    suffix_must = [0] * (num_groups + 1)
    suffix_candidates = [0] * (num_groups + 1)
    for gi in range(num_groups - 1, -1, -1):
        group = groups[gi]
        suffix_must[gi] = suffix_must[gi + 1] + any(must_flags[i] for i in group)
        suffix_candidates[gi] = suffix_candidates[gi + 1] | sum(bits[i] for i in group)

    selections: list[list[int]] = []
    chosen: list[int] = []
    nodes_visited = 0
    best_must_seen = 0

    def backtrack(gi: int, blocked_mask: int, cur_must: int) -> None:
        nonlocal nodes_visited, best_must_seen
        if nodes_visited >= max_search_nodes:
            return
        nodes_visited += 1

        if len(selections) >= max_results * 6 and cur_must + suffix_must[gi] < best_must_seen - 1:
            return

        if gi == num_groups:
            # Every class must either be chosen or conflict with one that was chosen.
            if chosen and blocked_mask == suffix_candidates[0]:
                best_must_seen = max(best_must_seen, cur_must)
                selections.append(chosen.copy())
            return

        compatible = [i for i in groups[gi] if not blocked_mask & bits[i]]
        for i in compatible:
            chosen.append(i)
            backtrack(gi + 1, blocked_mask | conflict_mask[i] | bits[i], cur_must + must_flags[i])
            chosen.pop()
            if nodes_visited >= max_search_nodes:
                return

        # Skipping can only yield a maximal selection if each compatible class
        # in this group could be blocked by a compatible class in a later group.
        later = suffix_candidates[gi + 1] & ~blocked_mask
        if all(conflict_mask[i] & later for i in compatible):
            backtrack(gi + 1, blocked_mask, cur_must)

    backtrack(0, 0, 0)
    return selections


def generate_arrangements(
    courses: list[CourseClass],
    max_results: int = 50,
    max_search_nodes: int = 120_000,
    *,
    strategy: ArrangementStrategy = ArrangementStrategy.BALANCED,
) -> list[Arrangement]:
    """
    Generate maximal non-overlapping course arrangements.

    Rules:
    1. Courses sharing the same kch_id are mutually exclusive (also considered overlapping).
    2. Courses whose parsed time slots intersect (same day, period, and week) are mutually exclusive.
    3. Every returned arrangement is maximal: no remaining course in the pool can be added
       without causing a same-course or time-overlap conflict ("尽可能多的不重叠课程").
    4. Default ranking priority:
       (a) More '特别想要' (MUST) courses first
       (b) More total non-overlapping courses ("尽可能多的不重叠课程")
       (c) More '一般' (NORMAL) courses over '可灵活丢弃' (OPTIONAL)
       (d) Higher feasibility probability: joint probability Π(p_i), then MUST-subset probability,
           then average probability (tie-breaker when any single p_i == 0), then expected count.
       Other strategies rank by joint probability, or by number of courses with p >= 0.8
       followed by expected enrollment count, before applying the default tie-breakers.
    """
    if not courses:
        return []

    n = len(courses)
    count_only = strategy == ArrangementStrategy.COURSE_COUNT
    slots_by_idx: list[list[TimeSlot]] = [parse_schedule(c.schedule_text) for c in courses]
    probs_by_idx: list[ProbabilityResult] = [
        _round2_default_probability(c) if count_only else compute_course_probability(c)
        for c in courses
    ]
    eff_p: list[float] = (
        [1.0] * n
        if count_only
        else [p.p if p.p is not None else UNFETCHED_FALLBACK_P for p in probs_by_idx]
    )
    desires: list[DesireLevel] = [c.normalized_desire() for c in courses]
    desire_ranks = [d.rank for d in desires]
    must_flags = [d == DesireLevel.MUST for d in desires]
    normal_flags = [d == DesireLevel.NORMAL for d in desires]
    stable_flags = [p >= STABLE_COURSE_PROBABILITY for p in eff_p]
    balanced = strategy == ArrangementStrategy.BALANCED

    # Group candidate teaching classes by course code (kch_id).
    # Courses without kch_id get a unique synthetic group per jxb_id.
    group_map: dict[str, list[int]] = {}
    for idx, c in enumerate(courses):
        gid = c.kch_id.strip() if c.kch_id and c.kch_id.strip() else f"__single_{c.jxb_id}_{idx}"
        group_map.setdefault(gid, []).append(idx)

    # Explore promising branches first because the search has a node budget.
    def search_priority(desire: int, probability: float) -> tuple[float, float]:
        return (desire, probability) if (balanced or count_only) else (probability, desire)

    for idxs in group_map.values():
        idxs.sort(key=lambda i: search_priority(desire_ranks[i], eff_p[i]), reverse=True)
    groups = sorted(
        group_map.values(),
        key=lambda idxs: (
            *search_priority(max(desire_ranks[i] for i in idxs), max(eff_p[i] for i in idxs)),
            -len(idxs),
        ),
        reverse=True,
    )

    # Precompute bitmask of conflicting class indices for every class index.
    # Two classes conflict if they share kch_id OR have overlapping TimeSlots.
    conflict_mask: list[int] = [0] * n
    for i in range(n):
        for j in range(i + 1, n):
            same_course = bool(courses[i].kch_id and courses[i].kch_id == courses[j].kch_id)
            if same_course or slots_conflict(slots_by_idx[i], slots_by_idx[j]):
                conflict_mask[i] |= 1 << j
                conflict_mask[j] |= 1 << i

    # Prune by MUST count for balanced, or by total course count (all flags True) for Round 2.
    if balanced:
        search_must_flags = must_flags
    elif count_only:
        search_must_flags = [True] * n
    else:
        search_must_flags = [False] * n
    if _native_search is None:
        selections = _search_python(groups, conflict_mask, search_must_flags, max_results, max_search_nodes)
    else:
        mask_bytes = (n + 7) // 8
        packed_conflicts = b"".join(mask.to_bytes(mask_bytes, "little") for mask in conflict_mask)
        selections = _native_search(
            groups,
            packed_conflicts,
            bytes(search_must_flags),
            max(0, min(sys.maxsize, max_results)),
            max(0, min(sys.maxsize, max_search_nodes)),
        )

    def score_selection(selected: list[int]) -> tuple[float, ...]:
        must_c = 0
        norm_c = 0
        joint_p = 1.0
        must_p = 1.0
        sum_p = 0.0
        for idx in selected:
            p = eff_p[idx]
            joint_p *= p
            sum_p += p
            if must_flags[idx]:
                must_c += 1
                must_p *= p
            norm_c += normal_flags[idx]
        if count_only:
            credits_sum = sum(float(courses[idx].credits or 0.0) for idx in selected)
            return (
                float(len(selected)),
                float(must_c),
                float(norm_c),
                round(credits_sum, 4),
            )
        avg_p = sum_p / len(selected) if selected else 0.0
        balanced_score = (
            float(must_c),
            float(len(selected)),
            float(norm_c),
            round(joint_p, 9),
            round(must_p, 9),
            round(avg_p, 9),
            round(sum_p, 9),
        )
        if strategy == ArrangementStrategy.JOINT_PROBABILITY:
            return (joint_p, *balanced_score)
        if strategy == ArrangementStrategy.STABLE_COURSES:
            stable_count = sum(stable_flags[idx] for idx in selected)
            return (stable_count, round(sum_p, 9), *balanced_score)
        return balanced_score

    # Share scoring and stable tie ordering across both search paths.
    if max_results >= 0:
        top_selections = heapq.nlargest(max_results, selections, key=score_selection)
    else:
        top_selections = sorted(selections, key=score_selection, reverse=True)[:max_results]

    results: list[Arrangement] = []
    for rank, idxs in enumerate(top_selections, start=1):
        # Display courses inside each arrangement ordered by desire desc, then weekday/period
        idxs_sorted = sorted(
            idxs,
            key=lambda i: (
                -desire_ranks[i],
                slots_by_idx[i][0].day if slots_by_idx[i] else 9,
                slots_by_idx[i][0].start_period if slots_by_idx[i] else 99,
            ),
        )
        items = [ArrangementItem(course=courses[i], prob=probs_by_idx[i]) for i in idxs_sorted]
        must_items = [it for i, it in zip(idxs_sorted, items) if must_flags[i]]
        must_c = len(must_items)
        norm_c = sum(normal_flags[i] for i in idxs_sorted)
        opt_c = len(items) - must_c - norm_c
        total_credits = sum(float(it.course.credits or 0.0) for it in items)
        joint_p = math.prod(it.effective_p() for it in items) if items else 0.0
        must_p = math.prod(it.effective_p() for it in must_items) if must_items else 1.0
        sum_p = sum(it.effective_p() for it in items)
        avg_p = sum_p / len(items) if items else 0.0
        has_unfetched = any(not it.prob.has_breakdown or it.prob.p is None for it in items)

        results.append(
            Arrangement(
                rank=rank,
                items=items,
                must_count=must_c,
                normal_count=norm_c,
                optional_count=opt_c,
                total_count=len(items),
                total_credits=total_credits,
                joint_probability=joint_p,
                must_probability=must_p,
                avg_probability=avg_p,
                expected_courses=sum_p,
                stable_count=sum(stable_flags[i] for i in idxs_sorted),
                has_unfetched=has_unfetched,
            )
        )

    return results
