from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .models import CourseClass, ProbabilityTier


@dataclass(frozen=True)
class ProbabilityResult:
    p: float | None               # Clamped [0.0, 1.0], None when unknown
    p_raw: float | None           # Unclamped ratio, None when a ratio isn't used
    remaining_for_plan: int | None
    total_quota: int
    senior_count: int | None
    preset_count: int | None
    plan_count: int | None
    has_breakdown: bool
    formula_text: str
    note: str = ""
    tier: ProbabilityTier = ProbabilityTier.PLAN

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
            "tier": self.tier.value,
        }


def compute_course_probability(course: CourseClass) -> ProbabilityResult:
    """
    Compute enrollment probability using the exact formula:
        p = (总名额 - 高年级名额 - 预置已选名额) / (培养方案已选人数)

    Edge-case conventions:
    - Manually marked preset: p=1.0, regardless of breakdown availability or quota.
    - Senior tier: compare total quota minus preset enrollments with senior enrollments.
      If the available seats cover them, p=1.0. Otherwise use the ratio, bounded below by zero.
    - Breakdown missing: returns p=None (caller may treat as neutral fallback when ranking).
    - Numerator <= 0: p=0.0 (no remaining quota for 培养方案 students).
    - Numerator > 0 and 培养方案已选人数 == 0: p=1.0 (quota available and zero competition).
    - Otherwise: p = min(1.0, max(0.0, remaining / plan_count)).
    """
    total_quota = max(0, int(course.capacity or 0))
    tier = course.probability_tier
    bd = course.breakdown
    p_raw = None
    quota_label = str(total_quota) if total_quota > 0 else "?"
    if bd is None:
        senior = preset = plan = remaining = None
        p = None
        formula_text = (
            f"({quota_label} - ?) / ?"
            if tier == ProbabilityTier.SENIOR
            else f"({quota_label} - ? - ?) / ?"
        )
        note = "尚未获取人数明细，请先刷新人数明细"
    elif total_quota <= 0:
        senior = max(0, int(bd.senior_count or 0))
        preset = max(0, int(bd.preset_count or 0))
        plan = max(0, int(bd.plan_count or 0))
        remaining = None
        p = None
        formula_text = (
            f"(? - {preset}) / {senior}"
            if tier == ProbabilityTier.SENIOR
            else f"(? - {senior} - {preset}) / {plan}"
        )
        note = "缺少总名额（课容量），请点击「刷新明细」自动补全"
    else:
        senior = max(0, int(bd.senior_count or 0))
        preset = max(0, int(bd.preset_count or 0))
        plan = max(0, int(bd.plan_count or 0))
        remaining = total_quota - senior - preset
        formula = f"({total_quota} - {senior} - {preset}) / {plan}"

        if tier == ProbabilityTier.SENIOR:
            available = total_quota - preset
            if available >= senior:
                p = 1.0
                formula_text = f"{total_quota} - {preset} = {available} ≥ {senior} → 100.0%"
                note = "扣除预置已选人数后的剩余名额足以覆盖高年级已选人数"
            elif senior > 0:
                p_raw = available / senior
                p = max(0.0, p_raw)
                formula_text = f"({total_quota} - {preset}) / {senior} → {p * 100:.1f}%"
                note = "总名额已被预置已选人数占满" if available <= 0 else ""
            else:
                p = 0.0
                formula_text = f"{total_quota} - {preset} = {available} < 0 → 0.0%"
                note = "预置已选人数已超过总名额"
        elif remaining <= 0:
            p = 0.0
            p_raw = (remaining / plan) if plan > 0 else 0.0
            formula_text = f"{formula} = {remaining}/{plan} → 0.0%"
            note = "总名额已被高年级与预置名额占满"
        elif plan == 0:
            p = 1.0
            formula_text = f"{formula} → 100.0%"
            note = "培养方案尚无人选且有剩余名额"
        else:
            p_raw = remaining / plan
            p = min(1.0, max(0.0, p_raw))
            formula_text = f"{formula} = {p_raw:.2f} → {p * 100:.1f}%"
            note = "剩余名额充足（高于培养方案已选人数）" if p_raw >= 1.0 else ""

    if tier == ProbabilityTier.PRESET:
        p = 1.0
        p_raw = None
        formula_text = "手动标记为预制 → 100.0%"
        note = "按本地预制标记计算选上概率"

    return ProbabilityResult(
        p=p,
        p_raw=p_raw,
        remaining_for_plan=remaining,
        total_quota=total_quota,
        senior_count=senior,
        preset_count=preset,
        plan_count=plan,
        has_breakdown=bd is not None,
        formula_text=formula_text,
        note=note,
        tier=tier,
    )
