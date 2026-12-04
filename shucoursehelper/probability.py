from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .models import CourseClass


@dataclass(frozen=True)
class ProbabilityResult:
    p: float | None               # Clamped [0.0, 1.0], None when breakdown not yet fetched
    p_raw: float | None           # Unclamped ratio, None when denominator==0 or unfetched
    remaining_for_plan: int | None
    total_quota: int
    senior_count: int | None
    preset_count: int | None
    plan_count: int | None
    has_breakdown: bool
    formula_text: str
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "p": round(self.p, 6) if self.p is not None else None,
            "p_percent": round(self.p * 100.0, 1) if self.p is not None else None,
            "p_raw": round(self.p_raw, 4) if self.p_raw is not None else None,
            "remaining_for_plan": self.remaining_for_plan,
            "total_quota": self.total_quota,
            "senior_count": self.senior_count,
            "preset_count": self.preset_count,
            "plan_count": self.plan_count,
            "has_breakdown": self.has_breakdown,
            "formula_text": self.formula_text,
            "note": self.note,
        }


def compute_course_probability(course: CourseClass) -> ProbabilityResult:
    """
    Compute enrollment probability using the exact formula:
        p = (总名额 - 高年级名额 - 预置已选名额) / (培养方案已选人数)

    Edge-case conventions:
    - Breakdown missing: returns p=None (caller may treat as neutral fallback when ranking).
    - Numerator <= 0: p=0.0 (no remaining quota for 培养方案 students).
    - Numerator > 0 and 培养方案已选人数 == 0: p=1.0 (quota available and zero competition).
    - Otherwise: p = min(1.0, max(0.0, remaining / plan_count)).
    """
    total_quota = max(0, int(course.capacity or 0))
    bd = course.breakdown
    if bd is None:
        return ProbabilityResult(
            p=None,
            p_raw=None,
            remaining_for_plan=None,
            total_quota=total_quota,
            senior_count=None,
            preset_count=None,
            plan_count=None,
            has_breakdown=False,
            formula_text=f"({total_quota} - ? - ?) / ?",
            note="尚未获取人数明细，请先刷新人数明细",
        )

    senior = max(0, int(bd.senior_count or 0))
    preset = max(0, int(bd.preset_count or 0))
    plan = max(0, int(bd.plan_count or 0))
    remaining = total_quota - senior - preset

    if remaining <= 0:
        p_raw = (remaining / plan) if plan > 0 else 0.0
        return ProbabilityResult(
            p=0.0,
            p_raw=p_raw,
            remaining_for_plan=remaining,
            total_quota=total_quota,
            senior_count=senior,
            preset_count=preset,
            plan_count=plan,
            has_breakdown=True,
            formula_text=f"({total_quota} - {senior} - {preset}) / {plan} = {remaining}/{plan} → 0.0%",
            note="总名额已被高年级与预置名额占满",
        )

    if plan == 0:
        return ProbabilityResult(
            p=1.0,
            p_raw=None,
            remaining_for_plan=remaining,
            total_quota=total_quota,
            senior_count=senior,
            preset_count=preset,
            plan_count=plan,
            has_breakdown=True,
            formula_text=f"({total_quota} - {senior} - {preset}) / 0 → 100.0%",
            note="培养方案尚无人选且有剩余名额",
        )

    p_raw = remaining / plan
    p_clamped = min(1.0, max(0.0, p_raw))
    note = "剩余名额充足（高于培养方案已选人数）" if p_raw >= 1.0 else ""
    return ProbabilityResult(
        p=p_clamped,
        p_raw=p_raw,
        remaining_for_plan=remaining,
        total_quota=total_quota,
        senior_count=senior,
        preset_count=preset,
        plan_count=plan,
        has_breakdown=True,
        formula_text=f"({total_quota} - {senior} - {preset}) / {plan} = {p_raw:.2f} → {p_clamped * 100:.1f}%",
        note=note,
    )
