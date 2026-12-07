from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class DesireLevel(str, Enum):
    MUST = "must"          # 特别想要
    NORMAL = "normal"      # 一般（默认）
    OPTIONAL = "optional"  # 可灵活丢弃

    @property
    def label_zh(self) -> str:
        return {
            DesireLevel.MUST: "特别想要",
            DesireLevel.NORMAL: "一般",
            DesireLevel.OPTIONAL: "可灵活丢弃",
        }[self]

    @property
    def rank(self) -> int:
        return {
            DesireLevel.MUST: 2,
            DesireLevel.NORMAL: 1,
            DesireLevel.OPTIONAL: 0,
        }[self]

    @classmethod
    def coerce(cls, value: str | None) -> "DesireLevel":
        if not value:
            return cls.NORMAL
        mapping = {
            "must": cls.MUST,
            "特别想要": cls.MUST,
            "normal": cls.NORMAL,
            "一般": cls.NORMAL,
            "optional": cls.OPTIONAL,
            "可灵活丢弃": cls.OPTIONAL,
        }
        return mapping.get(str(value).strip().lower(), mapping.get(str(value).strip(), cls.NORMAL))


class ProbabilityTier(str, Enum):
    PLAN = "plan"
    SENIOR = "senior"
    PRESET = "preset"


@dataclass(frozen=True)
class TimeSlot:
    day: int                    # 1=星期一 .. 7=星期日
    start_period: int           # 1..13
    end_period: int             # 1..13
    weeks: tuple[int, ...]      # Sorted unique week numbers (e.g. 1..16)
    week_label: str = ""        # Original week string e.g. "1-16周"
    raw: str = ""

    def overlaps(self, other: "TimeSlot") -> bool:
        if self.day != other.day:
            return False
        if self.end_period < other.start_period or other.end_period < self.start_period:
            return False
        if self.weeks and other.weeks:
            return bool(set(self.weeks).intersection(other.weeks))
        return True

    def period_overlaps(self, other: "TimeSlot") -> bool:
        """True if same weekday & overlapping periods regardless of weeks (for visual layout)."""
        if self.day != other.day:
            return False
        return not (self.end_period < other.start_period or other.end_period < self.start_period)

    def to_dict(self) -> dict[str, Any]:
        return {
            "day": self.day,
            "start_period": self.start_period,
            "end_period": self.end_period,
            "weeks": list(self.weeks),
            "week_label": self.week_label,
            "raw": self.raw,
        }


@dataclass
class Breakdown:
    preset_count: int = 0       # 预置已选人数
    plan_count: int = 0         # 培养方案已选人数
    senior_count: int = 0       # 高年级已选人数
    other_count: int = 0        # 其他已选人数
    total_real: int = 0         # 总计
    my_tier: str = ""           # 本人所属类型（★）
    tiers: list[dict[str, Any]] = field(default_factory=list)
    fetched_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "Breakdown | None":
        if not data:
            return None
        return cls(
            preset_count=int(data.get("preset_count") or 0),
            plan_count=int(data.get("plan_count") or 0),
            senior_count=int(data.get("senior_count") or 0),
            other_count=int(data.get("other_count") or 0),
            total_real=int(data.get("total_real") or 0),
            my_tier=str(data.get("my_tier") or ""),
            tiers=list(data.get("tiers") or []),
            fetched_at=str(data.get("fetched_at") or ""),
        )


@dataclass
class CourseClass:
    jxb_id: str
    kch_id: str
    kcmc: str
    jxbmc: str
    do_jxb_id: str = ""
    credits: float = 0.0
    teacher: str = ""
    teacher_title: str = ""
    teacher_id: str = ""
    schedule_text: str = ""
    location: str = ""
    campus: str = ""
    college: str = ""
    remark: str = ""
    teaching_mode: str = ""
    capacity: int = 0
    ref_enrolled: int = 0
    kklxdm: str = ""
    xkkz_id: str = ""
    cxbj: str = "0"
    xxkbj: str = "0"
    desire: str = DesireLevel.NORMAL.value
    breakdown: Breakdown | None = None
    source: str = "manual"      # live_search | page_scan | manual | demo
    created_at: str = ""
    updated_at: str = ""
    manual_preset: bool = False
    manual_senior: bool = False
    is_enrolled: bool = False

    @property
    def current_enrolled(self) -> int:
        if self.breakdown is not None:
            val = max(0, int(self.breakdown.total_real or 0))
        else:
            val = max(0, int(self.ref_enrolled or 0))
        cap = int(self.capacity or 0)
        if self.is_enrolled and cap > 0 and val > cap:
            return cap
        return val

    @property
    def remaining_seats(self) -> int | None:
        cap = int(self.capacity or 0)
        if cap <= 0:
            return None
        return cap - self.current_enrolled

    @property
    def is_full(self) -> bool:
        if self.is_enrolled:
            return False
        rem = self.remaining_seats
        return rem is not None and rem <= 0

    @property
    def probability_tier(self) -> ProbabilityTier:
        if self.manual_preset:
            return ProbabilityTier.PRESET
        if self.manual_senior:
            return ProbabilityTier.SENIOR
        return ProbabilityTier.PLAN

    def normalized_desire(self) -> DesireLevel:
        return DesireLevel.coerce(self.desire)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["desire"] = self.normalized_desire().value
        d["desire_label"] = self.normalized_desire().label_zh
        d["breakdown"] = self.breakdown.to_dict() if self.breakdown else None
        d["current_enrolled"] = self.current_enrolled
        d["remaining_seats"] = self.remaining_seats
        d["is_full"] = self.is_full
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CourseClass":
        bd = Breakdown.from_dict(data.get("breakdown"))
        return cls(
            jxb_id=str(data.get("jxb_id") or "").strip(),
            do_jxb_id=str(data.get("do_jxb_id") or data.get("jxb_id") or "").strip(),
            kch_id=str(data.get("kch_id") or "").strip(),
            kcmc=str(data.get("kcmc") or "").strip(),
            jxbmc=str(data.get("jxbmc") or data.get("kcmc") or "").strip(),
            credits=float(data.get("credits") or 0.0),
            teacher=str(data.get("teacher") or "").strip(),
            teacher_title=str(data.get("teacher_title") or "").strip(),
            teacher_id=str(data.get("teacher_id") or "").strip(),
            schedule_text=str(data.get("schedule_text") or "").strip(),
            location=str(data.get("location") or "").strip(),
            campus=str(data.get("campus") or "").strip(),
            college=str(data.get("college") or "").strip(),
            remark=str(data.get("remark") or "").strip(),
            teaching_mode=str(data.get("teaching_mode") or "").strip(),
            capacity=int(data.get("capacity") or 0),
            ref_enrolled=int(data.get("ref_enrolled") or 0),
            kklxdm=str(data.get("kklxdm") or "").strip(),
            xkkz_id=str(data.get("xkkz_id") or "").strip(),
            cxbj=str(data.get("cxbj") or "0").strip(),
            xxkbj=str(data.get("xxkbj") or "0").strip(),
            desire=DesireLevel.coerce(data.get("desire")).value,
            breakdown=bd,
            source=str(data.get("source") or "manual").strip(),
            created_at=str(data.get("created_at") or ""),
            updated_at=str(data.get("updated_at") or ""),
            manual_preset=data.get("manual_preset") is True,
            manual_senior=data.get("manual_senior") is True,
            is_enrolled=bool(data.get("is_enrolled")),
        )
