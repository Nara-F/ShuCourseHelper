from __future__ import annotations

import threading
import time
import uuid
from typing import Any

from .models import Breakdown, CourseClass, DesireLevel, ProbabilityTier
from .probability import compute_course_probability
from .recommender import ArrangementStrategy, STABLE_COURSE_PROBABILITY, generate_arrangements
from .schedule_parser import classes_conflict, parse_schedule, slots_conflict
from .shu_bridge import ShuPortalBridge
from .storage import CourseStorage


def build_demo_courses() -> list[CourseClass]:
    """Realistic SHU-style sample courses with overlaps & same-course candidates for offline preview."""
    return [
        CourseClass(
            jxb_id="DEMO_GBK_0001",
            kch_id="GBK2000006",
            kcmc="毛泽东思想和中国特色社会主义理论体系概论",
            jxbmc="毛泽东思想和中国特色社会主义理论体系概论-0001",
            credits=3.0,
            teacher="徐海峰",
            teacher_title="教授",
            teacher_id="10010001",
            schedule_text="星期一第1-2节{1-16周}\n星期三第1-2节{1-8周}",
            campus="宝山主区",
            college="马克思主义学院",
            capacity=135,
            ref_enrolled=131,
            desire=DesireLevel.MUST.value,
            breakdown=Breakdown(
                preset_count=72,
                plan_count=38,
                senior_count=20,
                other_count=1,
                total_real=131,
                my_tier="培养方案已选人数",
                tiers=[
                    {"label": "预置已选人数", "count": 72, "is_mine": False},
                    {"label": "培养方案已选人数", "count": 38, "is_mine": True},
                    {"label": "高年级已选人数", "count": 20, "is_mine": False},
                    {"label": "其他已选人数", "count": 1, "is_mine": False},
                ],
                fetched_at="demo",
            ),
            source="demo",
        ),
        CourseClass(
            jxb_id="DEMO_GBK_0004",
            kch_id="GBK2000006",
            kcmc="毛泽东思想和中国特色社会主义理论体系概论",
            jxbmc="毛泽东思想和中国特色社会主义理论体系概论-0004",
            credits=3.0,
            teacher="冯君妍",
            teacher_title="讲师",
            teacher_id="10010004",
            schedule_text="星期一第5-6节{1-16周}\n星期三第5-6节{1-8周}",
            campus="宝山主区",
            college="马克思主义学院",
            capacity=135,
            ref_enrolled=48,
            desire=DesireLevel.MUST.value,
            breakdown=Breakdown(
                preset_count=20,
                plan_count=22,
                senior_count=6,
                other_count=0,
                total_real=48,
                my_tier="培养方案已选人数",
                tiers=[
                    {"label": "预置已选人数", "count": 20, "is_mine": False},
                    {"label": "培养方案已选人数", "count": 22, "is_mine": True},
                    {"label": "高年级已选人数", "count": 6, "is_mine": False},
                    {"label": "其他已选人数", "count": 0, "is_mine": False},
                ],
                fetched_at="demo",
            ),
            source="demo",
        ),
        CourseClass(
            jxb_id="DEMO_DS_0001",
            kch_id="JBK1235005",
            kcmc="数据结构",
            jxbmc="数据结构-0001",
            credits=5.0,
            teacher="李培莹",
            teacher_title="讲师",
            teacher_id="10020001",
            schedule_text="星期二第3-4节{1-16周}\n星期四第1-2节{1-16周}",
            campus="宝山主区",
            college="计算机工程与科学学院",
            capacity=100,
            ref_enrolled=86,
            desire=DesireLevel.MUST.value,
            breakdown=Breakdown(
                preset_count=45,
                plan_count=32,
                senior_count=9,
                other_count=0,
                total_real=86,
                my_tier="培养方案已选人数",
                tiers=[
                    {"label": "预置已选人数", "count": 45, "is_mine": False},
                    {"label": "培养方案已选人数", "count": 32, "is_mine": True},
                    {"label": "高年级已选人数", "count": 9, "is_mine": False},
                    {"label": "其他已选人数", "count": 0, "is_mine": False},
                ],
                fetched_at="demo",
            ),
            source="demo",
        ),
        CourseClass(
            jxb_id="DEMO_CO_0002",
            kch_id="JBK1235003",
            kcmc="计算机组成原理",
            jxbmc="计算机组成原理-0002",
            credits=3.0,
            teacher="张远健",
            teacher_title="讲师",
            teacher_id="10020002",
            schedule_text="星期一第5-6节{1-16周}\n星期五第1-2节{9-16周}",
            campus="宝山主区",
            college="计算机工程与科学学院",
            capacity=90,
            ref_enrolled=88,
            desire=DesireLevel.NORMAL.value,
            breakdown=Breakdown(
                preset_count=40,
                plan_count=40,
                senior_count=8,
                other_count=0,
                total_real=88,
                my_tier="培养方案已选人数",
                tiers=[
                    {"label": "预置已选人数", "count": 40, "is_mine": False},
                    {"label": "培养方案已选人数", "count": 40, "is_mine": True},
                    {"label": "高年级已选人数", "count": 8, "is_mine": False},
                    {"label": "其他已选人数", "count": 0, "is_mine": False},
                ],
                fetched_at="demo",
            ),
            source="demo",
        ),
        CourseClass(
            jxb_id="DEMO_AI_0001",
            kch_id="XBK1235099",
            kcmc="人工智能导论",
            jxbmc="人工智能导论-0001",
            credits=2.0,
            teacher="陈明",
            teacher_title="副教授",
            teacher_id="10030001",
            schedule_text="星期一第1-2节{1-16周}",
            campus="宝山主区",
            college="计算机工程与科学学院",
            capacity=80,
            ref_enrolled=95,
            desire=DesireLevel.NORMAL.value,
            breakdown=Breakdown(
                preset_count=10,
                plan_count=65,
                senior_count=20,
                other_count=0,
                total_real=95,
                my_tier="培养方案已选人数",
                tiers=[
                    {"label": "预置已选人数", "count": 10, "is_mine": False},
                    {"label": "培养方案已选人数", "count": 65, "is_mine": True},
                    {"label": "高年级已选人数", "count": 20, "is_mine": False},
                    {"label": "其他已选人数", "count": 0, "is_mine": False},
                ],
                fetched_at="demo",
            ),
            source="demo",
        ),
        CourseClass(
            jxb_id="DEMO_ART_0001",
            kch_id="TBK0001201",
            kcmc="现代电影赏析",
            jxbmc="现代电影赏析-0001",
            credits=2.0,
            teacher="林艺",
            teacher_title="讲师",
            teacher_id="10040001",
            schedule_text="星期三第9-11节{1-16周}",
            campus="宝山主区",
            college="上海电影学院",
            capacity=120,
            ref_enrolled=142,
            desire=DesireLevel.OPTIONAL.value,
            breakdown=Breakdown(
                preset_count=0,
                plan_count=92,
                senior_count=50,
                other_count=0,
                total_real=142,
                my_tier="培养方案已选人数",
                tiers=[
                    {"label": "预置已选人数", "count": 0, "is_mine": False},
                    {"label": "培养方案已选人数", "count": 92, "is_mine": True},
                    {"label": "高年级已选人数", "count": 50, "is_mine": False},
                    {"label": "其他已选人数", "count": 0, "is_mine": False},
                ],
                fetched_at="demo",
            ),
            source="demo",
        ),
    ]


class HelperAPI:
    """pywebview JS-Python API exposed to the main GUI window."""

    def __init__(self, storage: CourseStorage, portal: Any | None = None) -> None:
        self.storage = storage
        self.portal = portal
        self.bridge = ShuPortalBridge(portal) if portal is not None else None
        self._busy_lock = threading.Lock()
        self._live_breakdown_lock = threading.Lock()
        self._apply_preview: tuple[str, dict[str, list[tuple[str, str, bool]]]] | None = None

    def attach_portal(self, portal: Any) -> None:
        with self._busy_lock:
            self.portal = portal
            self.bridge = ShuPortalBridge(portal)
            self._apply_preview = None

    @property
    def _portal_visible(self) -> bool:
        return self.portal is not None and self.portal.visible

    # -------------------------
    # Mode & Settings
    # -------------------------
    def get_app_state(self) -> dict[str, Any]:
        saved = self.storage.get_setting("arrangement_strategy", ArrangementStrategy.BALANCED.value)
        try:
            strategy = ArrangementStrategy(saved)
        except ValueError:
            strategy = ArrangementStrategy.BALANCED
        return self._build_app_state(strategy)

    def _build_app_state(self, strategy: ArrangementStrategy) -> dict[str, Any]:
        mode = self.storage.get_setting("selection_mode", "round1")
        if mode not in ("round1", "round2"):
            mode = "round1"
        courses = self.storage.list_courses()
        enriched = self._enrich_courses(courses)
        arrangements = []
        if mode == "round1":
            arrangements = [
                a.to_dict() for a in generate_arrangements(courses, max_results=50, strategy=strategy)
            ]
        return {
            "mode": mode,
            "arrangement_strategy": strategy.value,
            "stable_probability_percent": round(STABLE_COURSE_PROBABILITY * 100),
            "portal_visible": self._portal_visible,
            "courses": enriched,
            "arrangements": arrangements,
        }

    def set_mode(self, mode: str) -> dict[str, Any]:
        clean_mode = "round2" if mode == "round2" else "round1"
        self.storage.set_setting("selection_mode", clean_mode)
        return self.get_app_state()

    def set_arrangement_strategy(self, strategy: str) -> dict[str, Any]:
        try:
            choice = ArrangementStrategy(strategy)
        except ValueError:
            raise ValueError("未知的排列策略") from None
        state = self._build_app_state(choice)
        self.storage.set_setting("arrangement_strategy", choice.value)
        return state

    # -------------------------
    # Embedded Portal Controls
    # -------------------------
    def show_portal_window(self) -> dict[str, Any]:
        return self._set_portal_visible(True)

    def hide_portal_window(self) -> dict[str, Any]:
        return self._set_portal_visible(False)

    def _set_portal_visible(self, visible: bool) -> dict[str, Any]:
        portal = self.portal
        if portal is None:
            return {"ok": False, "error": "教务页尚未就绪"}
        try:
            if visible:
                portal.show()
            else:
                portal.hide()
            return {"ok": True, "portal_visible": portal.visible}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def toggle_portal_window(self) -> dict[str, Any]:
        return self.hide_portal_window() if self._portal_visible else self.show_portal_window()

    def get_portal_status(self) -> dict[str, Any]:
        if not self.bridge:
            return {"connected": False, "ready": False, "error": "教务页尚未就绪"}
        status = self.bridge.get_status()
        status["portal_visible"] = self._portal_visible
        return status

    def reload_portal(self) -> dict[str, Any]:
        if not self.bridge:
            return {"ok": False, "error": "教务页未启动"}
        try:
            self.bridge.reload_portal()
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    # -------------------------
    # Live Read-Only Crawling & Assisted Import
    # -------------------------
    def search_live_courses(
        self,
        keyword: str,
        fetch_breakdowns: bool = True,
        delay_ms: int = 350,
        schedule_filter: dict[str, int | bool | None] | None = None,
        search_offset: int = 1,
    ) -> dict[str, Any]:
        if not self.bridge:
            return {"ok": False, "error": "教务页尚未就绪"}
        try:
            filters = self._normalize_schedule_filter(schedule_filter)
            if type(search_offset) is not int or not 1 <= search_offset <= 2**31 - 40:
                raise ValueError("搜索位置无效，请重新搜索")
            res = self.bridge.search_courses(
                keyword, max_courses=8, schedule_filter=filters, search_offset=search_offset
            )
            next_offset = res.get("next_offset")
            warning = res.get("warning", "")
            return {
                "ok": True,
                "courses": res.get("courses") or [],
                "candidates": self._live_candidates(res.get("classes") or [], fetch_breakdowns, delay_ms),
                "has_more": next_offset is not None,
                "next_offset": next_offset,
                "partial": bool(warning),
                "warning": warning,
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    @staticmethod
    def _normalize_schedule_filter(schedule_filter: dict[str, int | bool | None] | None) -> dict[str, int | bool]:
        if schedule_filter is None:
            return {}
        if not isinstance(schedule_filter, dict):
            raise ValueError("上课时间筛选无效")
        result: dict[str, int | bool] = {}
        for key, limit in (("day", 7), ("start_period", 13), ("end_period", 13), ("period_count", 13)):
            value = schedule_filter.get(key)
            if value is not None:
                if type(value) is not int or not 1 <= value <= limit:
                    raise ValueError("星期或节次超出有效范围")
                result[key] = value
        start = result.get("start_period", result.get("end_period"))
        if start is not None:
            end = result.get("end_period", start)
            if start > end:
                raise ValueError("开始节次不能晚于结束节次")
            result.update(start_period=start, end_period=end)
        exclude_early = schedule_filter.get("exclude_early_morning")
        if exclude_early is not None:
            if type(exclude_early) is not bool:
                raise ValueError("排除早八筛选参数无效")
            if exclude_early:
                result["exclude_early_morning"] = True
        return result

    @staticmethod
    def _resolve_class_meta(
        bridge: Any,
        kch_id: str,
        jxb_id: str,
        cache: dict[str, dict[str, dict[str, Any]]],
    ) -> dict[str, Any]:
        if not bridge or not kch_id or not jxb_id:
            return {}
        if kch_id not in cache:
            by_code: dict[str, dict[str, Any]] = {}
            fetch_by_code = getattr(bridge, "fetch_course_classes_by_code", None)
            if callable(fetch_by_code):
                try:
                    res = fetch_by_code(kch_id)
                    if isinstance(res, dict):
                        by_code = {str(k): v for k, v in res.items() if isinstance(v, dict)}
                except Exception:
                    by_code = {}
            cache[kch_id] = by_code
        found = cache[kch_id].get(jxb_id)
        if isinstance(found, dict) and found:
            return found
        resolve_one = getattr(bridge, "resolve_fresh_do_jxb_id", None)
        if callable(resolve_one):
            try:
                single = resolve_one(kch_id, jxb_id)
                if isinstance(single, dict) and single:
                    cache[kch_id][jxb_id] = single
                    return single
            except Exception:
                pass
        return {}

    def _backfill_missing_capacities(
        self, raw_items: list[dict[str, Any]], delay_s: float = 0.2
    ) -> list[dict[str, Any]]:
        if not raw_items:
            return []
        saved_by_id = {c.jxb_id: c for c in self.storage.list_courses()}
        meta_cache: dict[str, dict[str, dict[str, Any]]] = {}
        queried_codes = 0
        out: list[dict[str, Any]] = []

        for item in raw_items:
            if not isinstance(item, dict):
                continue
            jxb_id = str(item.get("jxb_id") or "").strip()
            kch_id = str(item.get("kch_id") or "").strip()
            cap = int(item.get("capacity") or 0)
            if cap > 0 or not jxb_id or jxb_id.startswith(("MANUAL_", "DEMO_")):
                out.append(item)
                continue

            live_meta: dict[str, Any] = {}
            if self.bridge and kch_id:
                is_new_code = kch_id not in meta_cache
                if is_new_code and queried_codes > 0 and delay_s > 0:
                    time.sleep(delay_s)
                live_meta = self._resolve_class_meta(self.bridge, kch_id, jxb_id, meta_cache)
                if is_new_code:
                    queried_codes += 1

            saved = saved_by_id.get(jxb_id)
            live_cap = int(live_meta.get("capacity") or 0)
            merged_cap = live_cap or (int(saved.capacity or 0) if saved else 0)
            merged_ref = (
                int(live_meta.get("ref_enrolled") or 0)
                if live_cap > 0
                else (int(item.get("ref_enrolled") or 0) or (int(saved.ref_enrolled or 0) if saved else 0))
            )

            merged = {
                **item,
                "capacity": merged_cap,
                "ref_enrolled": merged_ref,
            }
            for field in (
                "do_jxb_id",
                "kcmc",
                "jxbmc",
                "teacher",
                "teacher_title",
                "teacher_id",
                "schedule_text",
                "location",
                "campus",
                "college",
                "remark",
                "teaching_mode",
                "kklxdm",
                "xkkz_id",
            ):
                if not merged.get(field):
                    val = live_meta.get(field) or (getattr(saved, field, "") if saved else "")
                    if val:
                        merged[field] = val
            if not float(merged.get("credits") or 0.0):
                cred = float(live_meta.get("credits") or (saved.credits if saved else 0.0) or 0.0)
                if cred > 0:
                    merged["credits"] = cred
            out.append(merged)

        return out

    def _live_candidates(
        self, raw_classes: list[dict[str, Any]], fetch_breakdowns: bool, delay_ms: int
    ) -> list[dict[str, Any]]:
        candidates = []
        seen_ids = set()
        extra_keys = ("is_preset", "status_label", "sxbj", "isktk", "jxbzls")
        for item in raw_classes:
            course = CourseClass.from_dict(item)
            if course.jxb_id and course.jxb_id in seen_ids:
                continue
            seen_ids.add(course.jxb_id)
            extras = {k: item[k] for k in extra_keys if k in item}
            candidates.append({
                **extras,
                **course.to_dict(),
                "slots": [slot.to_dict() for slot in parse_schedule(course.schedule_text)],
                "probability": compute_course_probability(course).to_dict(),
            })
        if fetch_breakdowns and candidates:
            return self.fetch_live_search_breakdowns(candidates, delay_ms)["candidates"]
        return candidates

    def fetch_live_search_breakdowns(
        self, candidates: list[dict[str, Any]], delay_ms: int = 350
    ) -> dict[str, Any]:
        """Enrich an already displayed batch without losing its usable data on failure."""
        if not isinstance(candidates, list) or any(not isinstance(item, dict) for item in candidates):
            return {"ok": False, "candidates": [], "partial": False, "warning": "教学班列表无效"}

        targets: dict[tuple[str, str], list[tuple[int, CourseClass]]] = {}
        try:
            delay_s = max(0.2, min(3.0, (delay_ms or 350) / 1000.0))
            for index, item in enumerate(candidates):
                course = CourseClass.from_dict(item)
                if course.kch_id and course.jxb_id and not course.jxb_id.startswith(("MANUAL_", "DEMO_")):
                    targets.setdefault((course.kch_id, course.jxb_id), []).append((index, course))
        except (AttributeError, TypeError, ValueError):
            return {"ok": False, "candidates": candidates, "partial": True, "warning": "教学班数据或查询间隔无效"}

        if not targets:
            return {"ok": True, "candidates": candidates, "partial": False, "warning": ""}
        bridge = self.bridge
        if not bridge:
            return {"ok": False, "candidates": candidates, "partial": True, "warning": "教务页尚未就绪"}
        if not self._live_breakdown_lock.acquire(blocking=False):
            return {"ok": True, "candidates": candidates, "partial": True, "warning": "另一批人数明细正在查询"}

        enriched = candidates.copy()
        meta_cache: dict[str, dict[str, dict[str, Any]]] = {}
        completed = 0
        stopped = ""
        next_start = time.monotonic()
        deadline = next_start + 12.0
        try:
            for (kch_id, jxb_id), entries in targets.items():
                now = time.monotonic()
                if max(now, next_start) >= deadline:
                    stopped = "查询达到本批时间上限"
                    break
                if now < next_start:
                    time.sleep(next_start - now)
                    now = time.monotonic()
                    if now >= deadline:
                        stopped = "查询达到本批时间上限"
                        break
                next_start = now + delay_s
                try:
                    breakdown = Breakdown.from_dict(bridge.fetch_breakdown(kch_id, jxb_id))
                except Exception as exc:
                    message = str(exc)
                    if isinstance(exc, TimeoutError) or "超时" in message:
                        stopped = "教务人数明细响应超时"
                        break
                    if "HTTP 429" in message or "过于频繁" in message:
                        stopped = "教务请求过于频繁"
                        break
                    if any(reason in message for reason in ("HTTP 401", "HTTP 403", "重新登录", "请先在教务页")):
                        stopped = "请确认教务登录状态"
                        break
                    continue
                if breakdown is None:
                    continue
                live_meta: dict[str, Any] = {}
                if any(course.capacity <= 0 and course.source != "live_search" for _, course in entries):
                    live_meta = self._resolve_class_meta(bridge, kch_id, jxb_id, meta_cache)
                live_cap = int(live_meta.get("capacity") or 0)
                live_ref = int(live_meta.get("ref_enrolled") or 0)
                for index, course in entries:
                    if course.capacity <= 0 and live_cap > 0:
                        course.capacity = live_cap
                        course.ref_enrolled = live_ref
                    course.breakdown = breakdown
                    patch: dict[str, Any] = {
                        "breakdown": breakdown.to_dict(),
                        "probability": compute_course_probability(course).to_dict(),
                    }
                    if course.capacity > 0 and int(enriched[index].get("capacity") or 0) <= 0:
                        patch["capacity"] = course.capacity
                        patch["ref_enrolled"] = course.ref_enrolled
                    enriched[index] = {
                        **enriched[index],
                        **patch,
                    }
                completed += 1
        finally:
            self._live_breakdown_lock.release()

        partial = completed < len(targets)
        warning = f"已获取 {completed} / {len(targets)} 个教学班的人数明细。" if partial else ""
        if stopped:
            warning += f"{stopped}。"
        return {"ok": True, "candidates": enriched, "partial": partial, "warning": warning}

    def scan_portal_page(self, fetch_breakdowns: bool = True, delay_ms: int = 350) -> dict[str, Any]:
        if not self.bridge:
            return {"ok": False, "error": "教务页未就绪"}
        try:
            raw_rows = self._backfill_missing_capacities(self.bridge.scan_visible_page())
            candidates = self._live_candidates(raw_rows, fetch_breakdowns, delay_ms)
            return {"ok": True, "candidates": candidates}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def fetch_live_selected(self, fetch_breakdowns: bool = False, delay_ms: int = 350) -> dict[str, Any]:
        if not self.bridge:
            return {"ok": False, "error": "教务页未就绪", "selected": []}
        try:
            raw_selected = [
                {**item, "source": item.get("source") or "page_scan"}
                for item in self.bridge.fetch_selected_courses()
            ]
            filled = self._backfill_missing_capacities(raw_selected)
            selected = self._live_candidates(filled, fetch_breakdowns, delay_ms)
            return {"ok": True, "selected": selected}
        except Exception as exc:
            return {"ok": False, "error": str(exc), "selected": []}

    def refresh_pool_breakdowns(self, delay_ms: int = 380) -> dict[str, Any]:
        if not self.bridge:
            return {"ok": False, "error": "教务页未就绪"}
        courses = self.storage.list_courses()
        delay_s = max(0.2, min(3.0, (delay_ms or 380) / 1000.0))
        meta_cache: dict[str, dict[str, dict[str, Any]]] = {}
        updated = 0
        failed: list[dict[str, str]] = []

        for idx, c in enumerate(courses):
            if not c.kch_id or not c.jxb_id or c.source == "demo":
                continue
            try:
                if c.capacity <= 0 and c.source != "manual" and not c.jxb_id.startswith("MANUAL_"):
                    live_meta = self._resolve_class_meta(self.bridge, c.kch_id, c.jxb_id, meta_cache)
                    live_cap = int(live_meta.get("capacity") or 0)
                    if live_cap > 0:
                        c.capacity = live_cap
                        c.ref_enrolled = int(live_meta.get("ref_enrolled") or c.ref_enrolled or 0)
                        for field in ("do_jxb_id", "campus", "college", "remark", "teaching_mode", "location"):
                            if not getattr(c, field, "") and live_meta.get(field):
                                setattr(c, field, str(live_meta[field]))
                        self.storage.upsert_course(c)

                bd_dict = self.bridge.fetch_breakdown(c.kch_id, c.jxb_id)
                bd = Breakdown.from_dict(bd_dict)
                if bd:
                    self.storage.update_breakdown(
                        c.jxb_id,
                        bd,
                        capacity=c.capacity if c.capacity > 0 else None,
                        ref_enrolled=c.ref_enrolled if c.capacity > 0 else None,
                    )
                    updated += 1
            except Exception as exc:
                failed.append({"jxb_id": c.jxb_id, "jxbmc": c.jxbmc, "error": str(exc)})
            if idx < len(courses) - 1:
                time.sleep(delay_s)

        return {
            "ok": True,
            "updated": updated,
            "failed": failed,
            "state": self.get_app_state(),
        }

    # -------------------------
    # Course Pool Management
    # -------------------------
    def import_courses(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        imported = 0
        for raw in items or []:
            if not raw.get("jxb_id"):
                raw = {**raw, "jxb_id": f"MANUAL_{uuid.uuid4().hex[:10]}"}
            course = CourseClass.from_dict(raw)
            if not course.kcmc and course.jxbmc:
                course.kcmc = course.jxbmc
            self.storage.upsert_course(course)
            imported += 1
        return {"ok": True, "imported": imported, "state": self.get_app_state()}

    def update_desire(self, jxb_id: str, desire: str, sync_same_course: bool = False) -> dict[str, Any]:
        ok = self.storage.update_desire(jxb_id, desire, sync_same_course=sync_same_course)
        return {"ok": ok, "state": self.get_app_state()}

    def update_manual_preset(self, jxb_id: str, manual_preset: bool) -> dict[str, Any]:
        if not isinstance(manual_preset, bool):
            return {"ok": False, "error": "预制状态无效"}
        if not self.storage.update_manual_preset(jxb_id, manual_preset):
            return {"ok": False, "error": "未找到该教学班"}
        return {"ok": True, "state": self.get_app_state()}

    def update_probability_tier(self, jxb_id: str, tier: str) -> dict[str, Any]:
        try:
            choice = ProbabilityTier(tier)
        except ValueError:
            return {"ok": False, "error": "概率估算档位无效"}
        if not self.storage.update_probability_tier(jxb_id, choice):
            return {"ok": False, "error": "未找到该教学班"}
        return {"ok": True, "state": self.get_app_state()}

    def delete_course(self, jxb_id: str) -> dict[str, Any]:
        ok = self.storage.delete_course(jxb_id)
        return {"ok": ok, "state": self.get_app_state()}

    def clear_courses(self) -> dict[str, Any]:
        removed = self.storage.clear_courses()
        return {"ok": True, "removed": removed, "state": self.get_app_state()}

    def load_demo_data(self) -> dict[str, Any]:
        for c in build_demo_courses():
            self.storage.upsert_course(c)
        return {"ok": True, "state": self.get_app_state()}

    # -------------------------
    # High-Availability One-Click Arrangement Apply
    # -------------------------
    def _get_apply_target_courses(self, jxb_ids: list[str]) -> list[CourseClass]:
        target_ids = set(jxb_ids)
        targets = [course for course in self.storage.list_courses() if course.jxb_id in target_ids]
        if not targets or len(targets) != len(target_ids):
            raise ValueError("未找到该排列对应的全部课程，请刷新排列建议")
        if any(course.source == "demo" for course in targets):
            raise ValueError("该排列包含离线示例课程，无法提交到真实教务系统")
        if any(course.source == "manual" or course.jxb_id.startswith("MANUAL_") for course in targets):
            raise ValueError("该排列包含手动录入或缺少教务教学班标识的课程，无法提交到真实教务系统")
        return targets

    @staticmethod
    def _apply_plan_signature(plan: dict[str, Any]) -> dict[str, list[tuple[str, str, bool]]]:
        signature = {}
        for phase in ("keep", "to_drop", "to_enroll"):
            courses = [
                (
                    str(course.get("jxb_id") or course.get("do_jxb_id") or ""),
                    str(course.get("kch_id") or ""),
                    phase == "to_drop" and bool(course.get("is_preset")),
                )
                for course in plan[phase]
            ]
            signature[phase] = courses if phase == "to_enroll" else sorted(courses)
        return signature

    def _build_apply_plan(self, target_courses: list[CourseClass], live_selected: list[dict[str, Any]]) -> dict[str, Any]:
        target_by_jxb = {c.jxb_id: c for c in target_courses}
        target_kch_set = {c.kch_id for c in target_courses if c.kch_id}
        target_slots = {c.jxb_id: parse_schedule(c.schedule_text) for c in target_courses}

        keep: list[dict[str, Any]] = []
        to_drop: list[dict[str, Any]] = []
        kept_jxb_ids: set[str] = set()

        for sel in live_selected:
            sel_jxb = sel.get("jxb_id") or ""
            sel_kch = sel.get("kch_id") or ""
            if sel_jxb in target_by_jxb:
                kept_jxb_ids.add(sel_jxb)
                keep.append(sel)
                continue

            reasons: list[str] = []
            if sel_kch and sel_kch in target_kch_set:
                reasons.append("同课程号更换教学班")

            sel_slots = parse_schedule(sel.get("schedule_text") or "")
            conflict_names: list[str] = []
            for tc in target_courses:
                if slots_conflict(sel_slots, target_slots[tc.jxb_id]):
                    conflict_names.append(tc.kcmc or tc.jxbmc)
            if conflict_names:
                reasons.append("时间冲突: " + "、".join(dict.fromkeys(conflict_names)))

            if reasons:
                to_drop.append(
                    {
                        **sel,
                        "reasons": reasons,
                    }
                )

        # Enroll in priority order: MUST first, then NORMAL, then OPTIONAL
        to_enroll_objs = [c for c in target_courses if c.jxb_id not in kept_jxb_ids]
        to_enroll_objs.sort(key=lambda c: c.normalized_desire().rank, reverse=True)
        to_enroll = [
            {
                **c.to_dict(),
                "probability": compute_course_probability(c).to_dict(),
            }
            for c in to_enroll_objs
        ]

        return {
            "keep": keep,
            "to_drop": to_drop,
            "to_enroll": to_enroll,
            "has_preset_drop": any(bool(d.get("is_preset")) for d in to_drop),
        }

    def preview_apply_arrangement(self, jxb_ids: list[str]) -> dict[str, Any]:
        if not self.bridge:
            return {"ok": False, "error": "教务页未就绪"}
        if not self._busy_lock.acquire(blocking=False):
            return {"ok": False, "error": "已有选退课任务正在执行，请等待完成"}

        try:
            target_courses = self._get_apply_target_courses(jxb_ids)
            live_selected = self.bridge.fetch_selected_courses()
            plan = self._build_apply_plan(target_courses, live_selected)
            preview_token = uuid.uuid4().hex
            self._apply_preview = (preview_token, self._apply_plan_signature(plan))
            return {"ok": True, "plan": plan, "preview_token": preview_token}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        finally:
            self._busy_lock.release()

    def execute_apply_arrangement(
        self, jxb_ids: list[str], delay_ms: int = 1000, preview_token: str = ""
    ) -> dict[str, Any]:
        """
        High-availability serial execution of an arrangement:
        1. Re-fetch live selected courses and verify the confirmed drop/enroll diff.
        2. Drop conflicting (same kch_id or overlapping time) courses serially with retry on transient failures.
        3. Wait briefly, refresh do_jxb_id for each target class, then enroll serially in priority order.
        """
        if not self.bridge:
            return {"ok": False, "error": "教务页未就绪"}
        if not self._busy_lock.acquire(blocking=False):
            return {"ok": False, "error": "已有选退课任务正在执行，请等待完成"}

        try:
            preview = self._apply_preview
            if not preview or preview[0] != preview_token:
                return {"ok": False, "preview_required": True, "error": "执行计划已失效，请重新预览并确认"}
            self._apply_preview = None
            try:
                target_courses = self._get_apply_target_courses(jxb_ids)
            except ValueError as exc:
                return {"ok": False, "preview_required": True, "error": str(exc)}

            live_selected = self.bridge.fetch_selected_courses()
            plan = self._build_apply_plan(target_courses, live_selected)
            if self._apply_plan_signature(plan) != preview[1]:
                return {"ok": False, "preview_required": True, "error": "教务课表或目标排列已变化，请重新预览并确认"}
            delay_s = max(0.6, min(4.0, (delay_ms or 1000) / 1000.0))

            logs: list[dict[str, Any]] = []
            drop_failures = 0
            enroll_failures = 0

            # Phase 1: Drop conflicting / same-kch courses serially
            for idx, d in enumerate(plan["to_drop"]):
                kch_id = d.get("kch_id") or ""
                do_jxb_id = d.get("do_jxb_id") or d.get("jxb_id") or ""
                name = d.get("jxbmc") or d.get("kcmc") or kch_id
                res = self._call_with_retry(
                    lambda: self.bridge.drop_course(kch_id, do_jxb_id),
                    retries=2,
                    backoff_s=1.5,
                )
                ok = bool(res.get("ok"))
                if not ok:
                    drop_failures += 1
                logs.append(
                    {
                        "phase": "drop",
                        "kch_id": kch_id,
                        "jxb_id": d.get("jxb_id"),
                        "name": name,
                        "ok": ok,
                        "msg": res.get("msg") or "",
                        "reasons": d.get("reasons") or [],
                    }
                )
                if idx < len(plan["to_drop"]) - 1:
                    time.sleep(delay_s)

            # Settle between drop and enroll phases
            if plan["to_drop"] and plan["to_enroll"]:
                time.sleep(1.0)

            # Phase 2: Enroll target courses serially (refreshing do_jxb_id for high availability)
            for idx, e in enumerate(plan["to_enroll"]):
                kch_id = e.get("kch_id") or ""
                jxb_id = e.get("jxb_id") or ""
                do_jxb_id = e.get("do_jxb_id") or jxb_id
                kcmc = e.get("kcmc") or e.get("jxbmc") or ""
                kklxdm = e.get("kklxdm") or ""
                xkkz_id = e.get("xkkz_id") or ""
                cxbj = e.get("cxbj") or "0"
                xxkbj = e.get("xxkbj") or "0"

                # Best-effort refresh of do_jxb_id from live server before submitting
                try:
                    fresh = self.bridge.resolve_fresh_do_jxb_id(kch_id, jxb_id)
                    if fresh:
                        do_jxb_id = fresh.get("do_jxb_id") or do_jxb_id
                        kklxdm = fresh.get("kklxdm") or kklxdm
                        xkkz_id = fresh.get("xkkz_id") or xkkz_id
                        cxbj = fresh.get("cxbj") or cxbj
                        xxkbj = fresh.get("xxkbj") or xxkbj
                except Exception:
                    pass

                res = self._call_with_retry(
                    lambda: self.bridge.enroll_course(
                        kch_id=kch_id,
                        do_jxb_id=do_jxb_id,
                        kcmc=kcmc,
                        kklxdm=kklxdm,
                        xkkz_id=xkkz_id,
                        cxbj=cxbj,
                        xxkbj=xxkbj,
                    ),
                    retries=2,
                    backoff_s=1.5,
                )
                ok = bool(res.get("ok"))
                if not ok:
                    enroll_failures += 1
                logs.append(
                    {
                        "phase": "enroll",
                        "kch_id": kch_id,
                        "jxb_id": jxb_id,
                        "name": e.get("jxbmc") or kcmc,
                        "ok": ok,
                        "msg": res.get("msg") or "",
                    }
                )
                if idx < len(plan["to_enroll"]) - 1:
                    time.sleep(delay_s)

            # The validated live list is already current when there were no changes.
            final_selected = live_selected
            if logs:
                final_selected = []
                try:
                    final_selected = self.bridge.fetch_selected_courses()
                except Exception:
                    pass
                self.reload_portal()

            return {
                "ok": (drop_failures == 0 and enroll_failures == 0),
                "drop_total": len(plan["to_drop"]),
                "drop_failures": drop_failures,
                "enroll_total": len(plan["to_enroll"]),
                "enroll_failures": enroll_failures,
                "kept_total": len(plan["keep"]),
                "logs": logs,
                "final_selected": final_selected,
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc), "logs": []}
        finally:
            self._busy_lock.release()

    def _call_with_retry(self, fn: Any, retries: int = 2, backoff_s: float = 1.5) -> dict[str, Any]:
        last: dict[str, Any] = {"ok": False, "msg": "未执行"}
        for attempt in range(retries + 1):
            try:
                res = fn()
                last = res if isinstance(res, dict) else {"ok": False, "msg": str(res)}
                if last.get("ok") or not last.get("transient"):
                    return last
            except Exception as exc:
                last = {"ok": False, "transient": True, "msg": str(exc)}
            if attempt < retries:
                time.sleep(backoff_s * (attempt + 1))
        return last

    # -------------------------
    # Internal Enrichment
    # -------------------------
    def _enrich_courses(self, courses: list[CourseClass]) -> list[dict[str, Any]]:
        slots_map = {c.jxb_id: parse_schedule(c.schedule_text) for c in courses}
        enriched = []
        for c in courses:
            prob = compute_course_probability(c)
            conflicts = []
            for other in courses:
                if other.jxb_id == c.jxb_id:
                    continue
                is_conf, reasons = classes_conflict(c, other, slots_map=slots_map)
                if is_conf:
                    conflicts.append(
                        {
                            "jxb_id": other.jxb_id,
                            "kch_id": other.kch_id,
                            "jxbmc": other.jxbmc,
                            "reasons": reasons,
                        }
                    )
            enriched.append(
                {
                    **c.to_dict(),
                    "slots": [s.to_dict() for s in slots_map[c.jxb_id]],
                    "probability": prob.to_dict(),
                    "conflicts": conflicts,
                }
            )
        return enriched
