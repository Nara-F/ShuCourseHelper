from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import Breakdown, CourseClass, DesireLevel, ProbabilityTier

_COURSE_COLUMNS: tuple[tuple[str, str], ...] = (
    ("round_mode", "'round1'"),
    ("jxb_id", "''"),
    ("do_jxb_id", "''"),
    ("kch_id", "''"),
    ("kcmc", "''"),
    ("jxbmc", "''"),
    ("credits", "0.0"),
    ("teacher", "''"),
    ("teacher_title", "''"),
    ("teacher_id", "''"),
    ("schedule_text", "''"),
    ("location", "''"),
    ("campus", "''"),
    ("college", "''"),
    ("remark", "''"),
    ("teaching_mode", "''"),
    ("capacity", "0"),
    ("ref_enrolled", "0"),
    ("kklxdm", "''"),
    ("xkkz_id", "''"),
    ("cxbj", "'0'"),
    ("xxkbj", "'0'"),
    ("desire", "'normal'"),
    ("breakdown_json", "NULL"),
    ("source", "'manual'"),
    ("created_at", "''"),
    ("updated_at", "''"),
    ("manual_preset", "0"),
    ("manual_senior", "0"),
    ("is_enrolled", "0"),
)

_CREATE_COURSES_SQL = """
CREATE TABLE IF NOT EXISTS {table} (
    round_mode TEXT NOT NULL DEFAULT 'round1',
    jxb_id TEXT NOT NULL,
    do_jxb_id TEXT NOT NULL DEFAULT '',
    kch_id TEXT NOT NULL DEFAULT '',
    kcmc TEXT NOT NULL DEFAULT '',
    jxbmc TEXT NOT NULL DEFAULT '',
    credits REAL NOT NULL DEFAULT 0.0,
    teacher TEXT NOT NULL DEFAULT '',
    teacher_title TEXT NOT NULL DEFAULT '',
    teacher_id TEXT NOT NULL DEFAULT '',
    schedule_text TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT '',
    campus TEXT NOT NULL DEFAULT '',
    college TEXT NOT NULL DEFAULT '',
    remark TEXT NOT NULL DEFAULT '',
    teaching_mode TEXT NOT NULL DEFAULT '',
    capacity INTEGER NOT NULL DEFAULT 0,
    ref_enrolled INTEGER NOT NULL DEFAULT 0,
    kklxdm TEXT NOT NULL DEFAULT '',
    xkkz_id TEXT NOT NULL DEFAULT '',
    cxbj TEXT NOT NULL DEFAULT '0',
    xxkbj TEXT NOT NULL DEFAULT '0',
    desire TEXT NOT NULL DEFAULT 'normal',
    breakdown_json TEXT,
    source TEXT NOT NULL DEFAULT 'manual',
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT '',
    manual_preset INTEGER NOT NULL DEFAULT 0,
    manual_senior INTEGER NOT NULL DEFAULT 0,
    is_enrolled INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (round_mode, jxb_id)
)
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _normalize_round_mode(round_mode: str | None) -> str:
    return "round2" if round_mode == "round2" else "round1"


class CourseStorage:
    """Lightweight SQLite persistence for pre-imported courses (separated by round), breakdowns, and settings."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                f"""
                {_CREATE_COURSES_SQL.format(table="courses")};

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )
            conn.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(courses)")}
            if "round_mode" not in columns:
                # Migrate legacy single-pool schema to composite PRIMARY KEY (round_mode, jxb_id),
                # preserving all existing courses under 'round1'.
                conn.execute("DROP TABLE IF EXISTS courses_v2_migrating")
                conn.execute(_CREATE_COURSES_SQL.format(table="courses_v2_migrating"))
                target_cols = ", ".join(col for col, _ in _COURSE_COLUMNS)
                select_exprs = ", ".join(
                    col if col in columns else default_expr for col, default_expr in _COURSE_COLUMNS
                )
                conn.execute(
                    f"INSERT INTO courses_v2_migrating ({target_cols}) SELECT {select_exprs} FROM courses"
                )
                conn.execute("DROP TABLE courses")
                conn.execute("ALTER TABLE courses_v2_migrating RENAME TO courses")
            else:
                if "manual_preset" not in columns:
                    conn.execute("ALTER TABLE courses ADD COLUMN manual_preset INTEGER NOT NULL DEFAULT 0")
                if "manual_senior" not in columns:
                    conn.execute("ALTER TABLE courses ADD COLUMN manual_senior INTEGER NOT NULL DEFAULT 0")
                if "is_enrolled" not in columns:
                    conn.execute("ALTER TABLE courses ADD COLUMN is_enrolled INTEGER NOT NULL DEFAULT 0")

    def get_setting(self, key: str, default: str = "") -> str:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, str(value)),
            )

    def list_courses(self, round_mode: str = "round1") -> list[CourseClass]:
        mode = _normalize_round_mode(round_mode)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM courses WHERE round_mode = ? ORDER BY created_at ASC, kch_id ASC, jxbmc ASC",
                (mode,),
            ).fetchall()
            return [self._row_to_course(r) for r in rows]

    def get_course(self, jxb_id: str, round_mode: str = "round1") -> CourseClass | None:
        mode = _normalize_round_mode(round_mode)
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM courses WHERE round_mode = ? AND jxb_id = ?",
                (mode, jxb_id),
            ).fetchone()
            return self._row_to_course(row) if row else None

    def upsert_course(self, course: CourseClass, round_mode: str = "round1") -> CourseClass:
        mode = _normalize_round_mode(round_mode)
        now = _now_iso()
        existing = self.get_course(course.jxb_id, round_mode=mode)
        created_at = existing.created_at if (existing and existing.created_at) else (course.created_at or now)
        updated_at = now
        bd = course.breakdown if (mode == "round2" and course.is_enrolled) else (course.breakdown or (existing.breakdown if existing else None))
        bd_json = json.dumps(bd.to_dict(), ensure_ascii=False) if bd else None
        desire = DesireLevel.coerce(course.desire).value

        preserve = existing is not None and course.source != "manual"
        in_cap = int(course.capacity or 0)
        in_ref = int(course.ref_enrolled or 0)
        capacity = in_cap if (in_cap > 0 or not preserve) else int(existing.capacity or 0)
        ref_enrolled = (
            in_ref
            if (in_cap > 0 or in_ref > 0 or not preserve)
            else int(existing.ref_enrolled or 0)
        )
        if mode == "round2" and course.is_enrolled and capacity > 0 and ref_enrolled > capacity:
            ref_enrolled = capacity
        kch_id = course.kch_id or (existing.kch_id if preserve else "")
        kcmc = course.kcmc or (existing.kcmc if preserve else "")
        jxbmc = course.jxbmc or (existing.jxbmc if preserve else "")
        credits = float(course.credits or 0.0) or (float(existing.credits or 0.0) if preserve else 0.0)
        teacher = course.teacher or (existing.teacher if preserve else "")
        teacher_title = course.teacher_title or (existing.teacher_title if preserve else "")
        teacher_id = course.teacher_id or (existing.teacher_id if preserve else "")
        schedule_text = course.schedule_text or (existing.schedule_text if preserve else "")
        location = course.location or (existing.location if preserve else "")
        campus = course.campus or (existing.campus if preserve else "")
        college = course.college or (existing.college if preserve else "")
        remark = course.remark or (existing.remark if preserve else "")
        teaching_mode = course.teaching_mode or (existing.teaching_mode if preserve else "")
        kklxdm = course.kklxdm or (existing.kklxdm if preserve else "")
        xkkz_id = course.xkkz_id or (existing.xkkz_id if preserve else "")

        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO courses (
                    round_mode, jxb_id, do_jxb_id, kch_id, kcmc, jxbmc, credits,
                    teacher, teacher_title, teacher_id, schedule_text,
                    location, campus, college, remark, teaching_mode,
                    capacity, ref_enrolled, kklxdm, xkkz_id, cxbj, xxkbj,
                    desire, breakdown_json, source, created_at, updated_at,
                    manual_preset, manual_senior, is_enrolled
                ) VALUES (
                    ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?
                )
                ON CONFLICT(round_mode, jxb_id) DO UPDATE SET
                    do_jxb_id = excluded.do_jxb_id,
                    kch_id = excluded.kch_id,
                    kcmc = excluded.kcmc,
                    jxbmc = excluded.jxbmc,
                    credits = excluded.credits,
                    teacher = excluded.teacher,
                    teacher_title = excluded.teacher_title,
                    teacher_id = excluded.teacher_id,
                    schedule_text = excluded.schedule_text,
                    location = excluded.location,
                    campus = excluded.campus,
                    college = excluded.college,
                    remark = excluded.remark,
                    teaching_mode = excluded.teaching_mode,
                    capacity = excluded.capacity,
                    ref_enrolled = excluded.ref_enrolled,
                    kklxdm = excluded.kklxdm,
                    xkkz_id = excluded.xkkz_id,
                    cxbj = excluded.cxbj,
                    xxkbj = excluded.xxkbj,
                    desire = excluded.desire,
                    breakdown_json = excluded.breakdown_json,
                    source = excluded.source,
                    updated_at = excluded.updated_at,
                    manual_preset = CASE WHEN excluded.manual_senior THEN 0
                                         ELSE MAX(courses.manual_preset, excluded.manual_preset) END,
                    manual_senior = CASE WHEN excluded.manual_preset THEN 0
                                         ELSE MAX(courses.manual_senior, excluded.manual_senior) END,
                    is_enrolled = CASE WHEN excluded.is_enrolled THEN 1
                                       ELSE courses.is_enrolled END
                """,
                (
                    mode,
                    course.jxb_id,
                    course.do_jxb_id or (existing.do_jxb_id if preserve else "") or course.jxb_id,
                    kch_id,
                    kcmc,
                    jxbmc,
                    credits,
                    teacher,
                    teacher_title,
                    teacher_id,
                    schedule_text,
                    location,
                    campus,
                    college,
                    remark,
                    teaching_mode,
                    capacity,
                    ref_enrolled,
                    kklxdm,
                    xkkz_id,
                    course.cxbj,
                    course.xxkbj,
                    desire,
                    bd_json,
                    course.source,
                    created_at,
                    updated_at,
                    int(course.manual_preset),
                    int(course.probability_tier == ProbabilityTier.SENIOR),
                    int(course.is_enrolled),
                ),
            )

        return self.get_course(course.jxb_id, round_mode=mode) or course

    def update_desire(
        self,
        jxb_id: str,
        desire: str,
        sync_same_course: bool = False,
        round_mode: str = "round1",
    ) -> bool:
        mode = _normalize_round_mode(round_mode)
        norm = DesireLevel.coerce(desire).value
        now = _now_iso()
        with self._lock, self._connect() as conn:
            if sync_same_course:
                row = conn.execute(
                    "SELECT kch_id FROM courses WHERE round_mode = ? AND jxb_id = ?",
                    (mode, jxb_id),
                ).fetchone()
                if not row:
                    return False
                kch_id = row["kch_id"]
                if kch_id:
                    conn.execute(
                        "UPDATE courses SET desire = ?, updated_at = ? WHERE round_mode = ? AND kch_id = ?",
                        (norm, now, mode, kch_id),
                    )
                    return True
            cur = conn.execute(
                "UPDATE courses SET desire = ?, updated_at = ? WHERE round_mode = ? AND jxb_id = ?",
                (norm, now, mode, jxb_id),
            )
            return cur.rowcount > 0

    def update_breakdown(
        self,
        jxb_id: str,
        breakdown: Breakdown,
        capacity: int | None = None,
        ref_enrolled: int | None = None,
        round_mode: str = "round1",
    ) -> bool:
        mode = _normalize_round_mode(round_mode)
        now = _now_iso()
        bd_json = json.dumps(breakdown.to_dict(), ensure_ascii=False)
        with self._lock, self._connect() as conn:
            if capacity is not None and capacity > 0 and ref_enrolled is not None:
                cur = conn.execute(
                    "UPDATE courses SET breakdown_json = ?, capacity = ?, ref_enrolled = ?, updated_at = ? "
                    "WHERE round_mode = ? AND jxb_id = ?",
                    (bd_json, int(capacity), int(ref_enrolled), now, mode, jxb_id),
                )
            elif capacity is not None and capacity > 0:
                cur = conn.execute(
                    "UPDATE courses SET breakdown_json = ?, capacity = ?, updated_at = ? "
                    "WHERE round_mode = ? AND jxb_id = ?",
                    (bd_json, int(capacity), now, mode, jxb_id),
                )
            else:
                cur = conn.execute(
                    "UPDATE courses SET breakdown_json = ?, updated_at = ? WHERE round_mode = ? AND jxb_id = ?",
                    (bd_json, now, mode, jxb_id),
                )
            return cur.rowcount > 0

    def update_manual_preset(
        self, jxb_id: str, manual_preset: bool, round_mode: str = "round1"
    ) -> bool:
        mode = _normalize_round_mode(round_mode)
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                """UPDATE courses SET manual_preset = ?,
                   manual_senior = CASE WHEN ? THEN 0 ELSE manual_senior END,
                   updated_at = ? WHERE round_mode = ? AND jxb_id = ?""",
                (int(manual_preset), int(manual_preset), _now_iso(), mode, jxb_id),
            )
            return cursor.rowcount > 0

    def update_probability_tier(
        self, jxb_id: str, tier: ProbabilityTier, round_mode: str = "round1"
    ) -> bool:
        mode = _normalize_round_mode(round_mode)
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                "UPDATE courses SET manual_preset = ?, manual_senior = ?, updated_at = ? "
                "WHERE round_mode = ? AND jxb_id = ?",
                (int(tier == ProbabilityTier.PRESET), int(tier == ProbabilityTier.SENIOR), _now_iso(), mode, jxb_id),
            )
            return cursor.rowcount > 0

    def update_seat_info(
        self,
        jxb_id: str,
        capacity: int,
        ref_enrolled: int,
        *,
        do_jxb_id: str = "",
        xkkz_id: str = "",
        kklxdm: str = "",
        clear_breakdown: bool = True,
        round_mode: str = "round2",
    ) -> bool:
        mode = _normalize_round_mode(round_mode)
        now = _now_iso()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT do_jxb_id, xkkz_id, kklxdm, capacity, breakdown_json, is_enrolled "
                "FROM courses WHERE round_mode = ? AND jxb_id = ?",
                (mode, jxb_id),
            ).fetchone()
            if not row:
                return False
            next_cap = int(capacity) if int(capacity or 0) > 0 else int(row["capacity"] or 0)
            next_ref = max(0, int(ref_enrolled or 0))
            if bool(row["is_enrolled"]) and next_cap > 0 and next_ref > next_cap:
                next_ref = next_cap
            next_do = do_jxb_id or row["do_jxb_id"]
            next_xkkz = xkkz_id or row["xkkz_id"]
            next_kklx = kklxdm or row["kklxdm"]
            next_bd = None if clear_breakdown else row["breakdown_json"]
            cur = conn.execute(
                """UPDATE courses
                   SET capacity = ?, ref_enrolled = ?, do_jxb_id = ?, xkkz_id = ?,
                       kklxdm = ?, breakdown_json = ?, updated_at = ?
                   WHERE round_mode = ? AND jxb_id = ?""",
                (next_cap, next_ref, next_do, next_xkkz, next_kklx, next_bd, now, mode, jxb_id),
            )
            return cur.rowcount > 0

    def mark_enrolled_jxb_ids(self, enrolled_ids: set[str], round_mode: str = "round2") -> None:
        mode = _normalize_round_mode(round_mode)
        now = _now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE courses SET is_enrolled = 0, updated_at = ? WHERE round_mode = ? AND is_enrolled != 0",
                (now, mode),
            )
            if enrolled_ids:
                placeholders = ",".join("?" for _ in enrolled_ids)
                conn.execute(
                    f"UPDATE courses SET is_enrolled = 1, updated_at = ? "
                    f"WHERE round_mode = ? AND jxb_id IN ({placeholders})",
                    (now, mode, *sorted(enrolled_ids)),
                )

    def delete_course(self, jxb_id: str, round_mode: str = "round1") -> bool:
        mode = _normalize_round_mode(round_mode)
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM courses WHERE round_mode = ? AND jxb_id = ?",
                (mode, jxb_id),
            )
            return cur.rowcount > 0

    def clear_courses(self, round_mode: str = "round1") -> int:
        mode = _normalize_round_mode(round_mode)
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM courses WHERE round_mode = ?", (mode,))
            return cur.rowcount

    def _row_to_course(self, row: sqlite3.Row) -> CourseClass:
        bd = None
        if row["breakdown_json"]:
            try:
                bd = Breakdown.from_dict(json.loads(row["breakdown_json"]))
            except Exception:
                bd = None
        return CourseClass(
            jxb_id=row["jxb_id"],
            do_jxb_id=row["do_jxb_id"],
            kch_id=row["kch_id"],
            kcmc=row["kcmc"],
            jxbmc=row["jxbmc"],
            credits=float(row["credits"] or 0.0),
            teacher=row["teacher"],
            teacher_title=row["teacher_title"],
            teacher_id=row["teacher_id"],
            schedule_text=row["schedule_text"],
            location=row["location"],
            campus=row["campus"],
            college=row["college"],
            remark=row["remark"],
            teaching_mode=row["teaching_mode"],
            capacity=int(row["capacity"] or 0),
            ref_enrolled=int(row["ref_enrolled"] or 0),
            kklxdm=row["kklxdm"],
            xkkz_id=row["xkkz_id"],
            cxbj=row["cxbj"],
            xxkbj=row["xxkbj"],
            desire=row["desire"],
            breakdown=bd,
            source=row["source"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            manual_preset=bool(row["manual_preset"]),
            manual_senior=bool(row["manual_senior"]),
            is_enrolled=bool(row["is_enrolled"]) if "is_enrolled" in row.keys() else False,
        )
