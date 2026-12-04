from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from .models import CourseClass, DesireLevel, TimeSlot
from .probability import ProbabilityResult, compute_course_probability
from .schedule_parser import parse_schedule, slots_conflict

UNFETCHED_FALLBACK_P = 0.5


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
            "has_unfetched": self.has_unfetched,
            "courses": [
                {
                    **it.course.to_dict(),
                    "probability": it.prob.to_dict(),
                }
                for it in self.items
            ],
        }


def generate_arrangements(
    courses: list[CourseClass],
    max_results: int = 50,
    max_search_nodes: int = 120_000,
) -> list[Arrangement]:
    """
    Generate maximal non-overlapping course arrangements.

    Rules:
    1. Courses sharing the same kch_id are mutually exclusive (also considered overlapping).
    2. Courses whose parsed time slots intersect (same day, period, and week) are mutually exclusive.
    3. Every returned arrangement is maximal: no remaining course in the pool can be added
       without causing a same-course or time-overlap conflict ("尽可能多的不重叠课程").
    4. Ranking priority:
       (a) More '特别想要' (MUST) courses first
       (b) More total non-overlapping courses ("尽可能多的不重叠课程")
       (c) More '一般' (NORMAL) courses over '可灵活丢弃' (OPTIONAL)
       (d) Higher feasibility probability: joint probability Π(p_i), then MUST-subset probability,
           then average probability (tie-breaker when any single p_i == 0), then expected count.
    """
    if not courses:
        return []

    n = len(courses)
    slots_by_idx: list[list[TimeSlot]] = [parse_schedule(c.schedule_text) for c in courses]
    probs_by_idx: list[ProbabilityResult] = [compute_course_probability(c) for c in courses]
    eff_p: list[float] = [
        p.p if p.p is not None else UNFETCHED_FALLBACK_P for p in probs_by_idx
    ]
    desires: list[DesireLevel] = [c.normalized_desire() for c in courses]

    # Group candidate teaching classes by course code (kch_id).
    # Courses without kch_id get a unique synthetic group per jxb_id.
    group_map: dict[str, list[int]] = {}
    for idx, c in enumerate(courses):
        gid = c.kch_id.strip() if c.kch_id and c.kch_id.strip() else f"__single_{c.jxb_id}_{idx}"
        group_map.setdefault(gid, []).append(idx)

    # Sort classes within each course group: higher desire first, then higher p first.
    for gid, idxs in group_map.items():
        idxs.sort(key=lambda i: (desires[i].rank, eff_p[i]), reverse=True)

    # Order groups: MUST groups first, then NORMAL, then OPTIONAL; within tier, highest best-p first.
    groups: list[list[int]] = sorted(
        group_map.values(),
        key=lambda idxs: (
            max(desires[i].rank for i in idxs),
            max(eff_p[i] for i in idxs),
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

    num_groups = len(groups)
    all_candidates_mask = (1 << n) - 1

    # Suffix upper bounds on how many MUST / total groups remain (for light pruning if pool is huge)
    group_has_must = [any(desires[i] == DesireLevel.MUST for i in g) for g in groups]
    suffix_must = [0] * (num_groups + 1)
    for gi in range(num_groups - 1, -1, -1):
        suffix_must[gi] = suffix_must[gi + 1] + (1 if group_has_must[gi] else 0)

    # Search maximal independent sets picking <= 1 class per course group
    raw_solutions: list[tuple[tuple[float, ...], list[int]]] = []
    seen_sets: set[int] = set()
    nodes_visited = 0

    # Keep track of the best (must_count, total_count) seen so far only when search space is very large
    best_must_seen = 0

    def score_selection(selected: list[int]) -> tuple[float, ...]:
        must_c = 0
        norm_c = 0
        joint_p = 1.0
        must_p = 1.0
        sum_p = 0.0
        for idx in selected:
            d = desires[idx]
            p = eff_p[idx]
            joint_p *= p
            sum_p += p
            if d == DesireLevel.MUST:
                must_c += 1
                must_p *= p
            elif d == DesireLevel.NORMAL:
                norm_c += 1
        avg_p = sum_p / len(selected) if selected else 0.0
        return (
            float(must_c),
            float(len(selected)),
            float(norm_c),
            round(joint_p, 9),
            round(must_p, 9),
            round(avg_p, 9),
            round(sum_p, 9),
        )

    def is_maximal(chosen_mask: int, blocked_mask: int) -> bool:
        # Any unchosen class that does NOT conflict with any chosen class violates maximality.
        remaining_compatible = all_candidates_mask & ~chosen_mask & ~blocked_mask
        return remaining_compatible == 0

    def backtrack(
        gi: int,
        chosen: list[int],
        chosen_mask: int,
        blocked_mask: int,
        cur_must: int,
    ) -> None:
        nonlocal nodes_visited, best_must_seen
        if nodes_visited >= max_search_nodes:
            return
        nodes_visited += 1

        # If we already found lots of solutions and this branch cannot even reach (best_must_seen - 1), prune
        if len(raw_solutions) >= max_results * 6 and (cur_must + suffix_must[gi]) < max(0, best_must_seen - 1):
            return

        if gi == num_groups:
            if not chosen:
                return
            if chosen_mask in seen_sets:
                return
            if not is_maximal(chosen_mask, blocked_mask):
                return
            seen_sets.add(chosen_mask)
            if cur_must > best_must_seen:
                best_must_seen = cur_must
            raw_solutions.append((score_selection(chosen), list(chosen)))
            return

        group = groups[gi]
        compatible_in_group = [idx for idx in group if not (blocked_mask & (1 << idx))]

        # Try picking each compatible class in this group (best desire/p first)
        for idx in compatible_in_group:
            chosen.append(idx)
            backtrack(
                gi + 1,
                chosen,
                chosen_mask | (1 << idx),
                blocked_mask | conflict_mask[idx] | (1 << idx),
                cur_must + (1 if desires[idx] == DesireLevel.MUST else 0),
            )
            chosen.pop()
            if nodes_visited >= max_search_nodes:
                return

        # Only consider skipping this group if either:
        # - No class in this group is compatible right now, OR
        # - A later group could potentially conflict with every currently compatible class in this group.
        # (If a compatible class in this group conflicts with NOTHING in later groups, skipping it can never be maximal!)
        can_skip = not compatible_in_group
        if not can_skip:
            later_mask = 0
            for lgi in range(gi + 1, num_groups):
                for lidx in groups[lgi]:
                    if not (blocked_mask & (1 << lidx)):
                        later_mask |= 1 << lidx
            # Skipping can lead to a maximal set only if every compatible class in `group`
            # has at least one conflict among remaining later candidates.
            can_skip = all(bool(conflict_mask[idx] & later_mask) for idx in compatible_in_group)

        if can_skip:
            backtrack(gi + 1, chosen, chosen_mask, blocked_mask, cur_must)

    backtrack(0, [], 0, 0, 0)

    # Sort descending by composite priority tuple
    raw_solutions.sort(key=lambda item: item[0], reverse=True)

    results: list[Arrangement] = []
    for rank, (_, idxs) in enumerate(raw_solutions[:max_results], start=1):
        # Display courses inside each arrangement ordered by desire desc, then weekday/period
        idxs_sorted = sorted(
            idxs,
            key=lambda i: (
                -desires[i].rank,
                slots_by_idx[i][0].day if slots_by_idx[i] else 9,
                slots_by_idx[i][0].start_period if slots_by_idx[i] else 99,
            ),
        )
        items = [ArrangementItem(course=courses[i], prob=probs_by_idx[i]) for i in idxs_sorted]
        must_c = sum(1 for it in items if it.course.normalized_desire() == DesireLevel.MUST)
        norm_c = sum(1 for it in items if it.course.normalized_desire() == DesireLevel.NORMAL)
        opt_c = sum(1 for it in items if it.course.normalized_desire() == DesireLevel.OPTIONAL)
        total_credits = sum(float(it.course.credits or 0.0) for it in items)
        joint_p = math.prod(it.effective_p() for it in items) if items else 0.0
        must_items = [it for it in items if it.course.normalized_desire() == DesireLevel.MUST]
        must_p = math.prod(it.effective_p() for it in must_items) if must_items else 1.0
        sum_p = sum(it.effective_p() for it in items)
        avg_p = sum_p / len(items) if items else 0.0
        has_unfetched = any(not it.prob.has_breakdown for it in items)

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
                has_unfetched=has_unfetched,
            )
        )

    return results
