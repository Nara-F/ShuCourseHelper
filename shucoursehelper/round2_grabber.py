from __future__ import annotations

import inspect
import random
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from .models import CourseClass
from .portal_failover import GrabRecovery, PortalAuthError, PortalSwitchError, grab_recovery
from .schedule_parser import parse_schedule, slots_conflict

_CONGESTION_BACKOFFS_S = (0.45, 0.80, 1.25, 1.80, 2.50)
_RATE_LIMIT_BACKOFFS_S = (1.50, 2.50, 4.00, 6.00, 8.00)
_NOT_OPEN_BACKOFFS_S = (0.45, 0.55, 0.80, 1.05, 1.35)
_MAX_CONSECUTIVE_RATE_LIMIT_WAVES = 5
_MAX_CONSECUTIVE_VALIDATION_WAVES = 3
_MAX_CONSECUTIVE_AUTH_WAVES = 2
_DEFAULT_MAX_CONCURRENCY = 2
_MAX_ALLOWED_CONCURRENCY = 4
_DEFAULT_MAX_DURATION_SEC = 180
_MAX_ALLOWED_DURATION_SEC = 600
_MAX_ALLOWED_ADVANCE_MS = 1000
_WAVE_STAGGER_MS = 140
_MAX_EVENTS = 160


def _now_hms() -> str:
    return datetime.now().strftime("%H:%M:%S.%f")[:-3]


def _iso_from_epoch(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).astimezone().isoformat(timespec="seconds")


def _call_with_optional_kwargs(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Pass supported optional keyword arguments while remaining compatible with minimal mock bridges."""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return fn(*args, **kwargs)
    params = sig.parameters
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return fn(*args, **kwargs)
    filtered = {k: v for k, v in kwargs.items() if k in params}
    return fn(*args, **filtered)


@dataclass
class _GrabTask:
    task_id: str
    backup_generation: int = 0
    cancel_event: threading.Event = field(default_factory=threading.Event)
    finished_event: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None


def build_round2_grab_plan(
    target_courses: list[CourseClass],
    live_selected: list[dict[str, Any]],
    *,
    drop_unmatched: bool = True,
) -> dict[str, Any]:
    """
    Build a dependency-aware Round 2 drop + enroll execution plan.

    - `keep`: live selected courses already present in `target_courses`.
    - `to_drop`: live selected courses that conflict with `target_courses` (same `kch_id`
      or overlapping time slots), plus non-conflicting unmatched courses when `drop_unmatched=True`.
    - `to_enroll`: target courses not yet selected, each annotated with `blocked_by`
      listing the exact `jxb_id`s in `to_drop` that must be dropped before enrolling it.
    """
    target_by_jxb = {c.jxb_id: c for c in target_courses}
    target_kch_set = {c.kch_id for c in target_courses if c.kch_id}
    target_slots = {c.jxb_id: parse_schedule(c.schedule_text) for c in target_courses}

    keep: list[dict[str, Any]] = []
    to_drop: list[dict[str, Any]] = []
    kept_jxb_ids: set[str] = set()
    drop_slots_by_jxb: dict[str, list[Any]] = {}

    for sel in live_selected:
        sel_jxb = str(sel.get("jxb_id") or "").strip()
        sel_kch = str(sel.get("kch_id") or "").strip()
        if sel_jxb and sel_jxb in target_by_jxb:
            kept_jxb_ids.add(sel_jxb)
            keep.append(sel)
            continue

        reasons: list[str] = []
        if sel_kch and sel_kch in target_kch_set:
            reasons.append("同课程号更换教学班")

        sel_slots = parse_schedule(str(sel.get("schedule_text") or ""))
        conflict_names: list[str] = []
        for tc in target_courses:
            if slots_conflict(sel_slots, target_slots[tc.jxb_id]):
                conflict_names.append(tc.kcmc or tc.jxbmc)
        if conflict_names:
            reasons.append("时间冲突: " + "、".join(dict.fromkeys(conflict_names)))

        required_drop = bool(reasons)
        if not reasons and drop_unmatched:
            reasons.append("不在目标选课方案中")

        if reasons:
            entry = {
                **sel,
                "jxb_id": sel_jxb or str(sel.get("do_jxb_id") or ""),
                "do_jxb_id": str(sel.get("do_jxb_id") or sel_jxb),
                "kch_id": sel_kch,
                "reasons": reasons,
                "required_drop": required_drop,
            }
            to_drop.append(entry)
            drop_slots_by_jxb[entry["jxb_id"]] = sel_slots

    # Compute per-enroll blockers (only drops that share kch_id or overlap time)
    to_enroll_objs = [c for c in target_courses if c.jxb_id not in kept_jxb_ids]
    blockers_map: dict[str, list[str]] = {}
    blocker_priority: dict[str, int] = {}
    for tc in to_enroll_objs:
        tc_slots = target_slots[tc.jxb_id]
        blocked_by: list[str] = []
        for d in to_drop:
            d_jxb = d["jxb_id"]
            same_kch = bool(tc.kch_id and d.get("kch_id") and tc.kch_id == d["kch_id"])
            time_conf = slots_conflict(tc_slots, drop_slots_by_jxb.get(d_jxb, []))
            if same_kch or time_conf:
                blocked_by.append(d_jxb)
                blocker_priority[d_jxb] = max(blocker_priority.get(d_jxb, 0), tc.normalized_desire().rank + 1)
        blockers_map[tc.jxb_id] = blocked_by

    # Drop courses that unblock higher-desire targets first, then required drops before unmatched drops.
    to_drop.sort(
        key=lambda d: (
            blocker_priority.get(d["jxb_id"], 0),
            1 if d.get("required_drop") else 0,
        ),
        reverse=True,
    )

    # Enroll higher-desire courses first; among equal desire, unblocked courses first.
    to_enroll_objs.sort(
        key=lambda c: (
            -c.normalized_desire().rank,
            1 if blockers_map[c.jxb_id] else 0,
            c.jxb_id,
        )
    )
    to_enroll = [
        {
            **c.to_dict(),
            "blocked_by": blockers_map[c.jxb_id],
        }
        for c in to_enroll_objs
    ]

    unmatched_drop_count = sum(1 for d in to_drop if not d.get("required_drop"))
    return {
        "keep": keep,
        "to_drop": to_drop,
        "to_enroll": to_enroll,
        "has_preset_drop": any(bool(d.get("is_preset")) for d in to_drop),
        "unmatched_drop_count": unmatched_drop_count,
        "drop_unmatched": drop_unmatched,
    }


class Round2GrabEngine:
    """
    High-performance, high-availability Round 2 timed course grab engine.

    Designed for SHU jwxt opening spikes where the server may return prolonged 404s,
    502/503/504/429 responses, HTML error pages, or stalled TCP timeouts:
    - Each task holds an isolated cancellation token & ownership ID; an old task can never
      submit requests or mutate state after cancellation, and a new task waits for old worker exit.
    - Keeps session alive while armed and pre-warms fresh `do_jxb_id`/`xkkz_id` under a hard
      prewarm deadline so firing at T=0 is never delayed.
    - Propagates remaining time budget into every WebView wave & request.
    - Honors HTTP 429 `Retry-After` ahead of partial-success branches and ramps concurrency gradually.
    - Switches to bounded single-action probe mode during sustained 404/5xx outages.
    - Reconciles ambiguous timeouts and performs authoritative bidirectional ground-truth
      verification at the end, reporting unverified items clearly if the verification query fails.
    """

    def __init__(
        self,
        *,
        get_bridge: Callable[[], Any | None],
        resolve_targets: Callable[[list[str]], list[CourseClass]],
        on_complete: Callable[[list[dict[str, Any]]], None] | None = None,
    ) -> None:
        self._get_bridge = get_bridge
        self._resolve_targets = resolve_targets
        self._on_complete = on_complete
        self._lock = threading.RLock()
        self._active_task: _GrabTask | None = None
        self._state: dict[str, Any] = self._empty_state()

    @staticmethod
    def _empty_state() -> dict[str, Any]:
        return {
            "task_id": "",
            "status": "idle",
            "arrangement_rank": None,
            "target_jxb_ids": [],
            "target_epoch": None,
            "target_time": "",
            "advance_ms": 0,
            "max_duration_sec": _DEFAULT_MAX_DURATION_SEC,
            "drop_unmatched": True,
            "rollback_on_failure": True,
            "max_concurrency": _DEFAULT_MAX_CONCURRENCY,
            "current_concurrency": _DEFAULT_MAX_CONCURRENCY,
            "server_offset_ms": None,
            "wave_count": 0,
            "total_requests": 0,
            "http_404_count": 0,
            "congestion_count": 0,
            "rate_limit_count": 0,
            "timeout_count": 0,
            "consecutive_congestion_waves": 0,
            "not_open_waves": 0,
            "consecutive_rate_limit_waves": 0,
            "consecutive_validation_waves": 0,
            "in_probe_mode": False,
            "current_backoff_ms": 0,
            "health_state": "healthy",
            "auth_warning": False,
            "risk_stopped": False,
            "risk_stop_reason": "",
            "plan": None,
            "drops": [],
            "enrolls": [],
            "rollbacks": [],
            "events": [],
            "summary": None,
            "final_selected": [],
            "error": "",
            "started_at": "",
            "finished_at": "",
        }

    def is_active(self) -> bool:
        with self._lock:
            return self._state["status"] in ("armed", "prewarming", "running", "verifying", "cancelling")

    def _owns_state_locked(self, task: _GrabTask) -> bool:
        return self._active_task is task and self._state["task_id"] == task.task_id

    def _can_submit(self, task: _GrabTask) -> bool:
        with self._lock:
            return (not task.cancel_event.is_set()) and self._owns_state_locked(task)

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            st = {
                **self._state,
                "drops": [dict(d) for d in self._state["drops"]],
                "enrolls": [dict(e) for e in self._state["enrolls"]],
                "rollbacks": [dict(r) for r in self._state["rollbacks"]],
                "events": list(self._state["events"]),
            }
            target_epoch = st.get("target_epoch")
            if target_epoch is not None and st["status"] in ("armed", "prewarming"):
                fire_at = target_epoch - (st["advance_ms"] / 1000.0)
                st["remaining_ms"] = max(0, int(round((fire_at - time.time()) * 1000)))
            else:
                st["remaining_ms"] = 0
            return st

    def start(
        self,
        *,
        jxb_ids: list[str],
        target_epoch: float | None,
        arrangement_rank: int | None = None,
        advance_ms: int = 0,
        max_duration_sec: int = _DEFAULT_MAX_DURATION_SEC,
        drop_unmatched: bool = True,
        rollback_on_failure: bool = True,
        max_concurrency: int = _DEFAULT_MAX_CONCURRENCY,
        initial_plan: dict[str, Any] | None = None,
        background: bool = True,
    ) -> dict[str, Any]:
        bridge = self._get_bridge()
        if not bridge:
            return {"ok": False, "error": "教务页尚未就绪，请先进入教务并打开选课页面"}

        targets = self._resolve_targets(jxb_ids)
        clean_advance = max(0, min(_MAX_ALLOWED_ADVANCE_MS, int(advance_ms or 0)))
        clean_duration = max(15, min(_MAX_ALLOWED_DURATION_SEC, int(max_duration_sec or _DEFAULT_MAX_DURATION_SEC)))
        clean_conc = max(1, min(_MAX_ALLOWED_CONCURRENCY, int(max_concurrency or _DEFAULT_MAX_CONCURRENCY)))
        now = time.time()
        effective_epoch = float(target_epoch) if target_epoch is not None else now

        # Wait briefly if a previously cancelled task is finishing its exit path
        prev_to_wait: _GrabTask | None = None
        with self._lock:
            prev = self._active_task
            if prev is not None and not prev.finished_event.is_set():
                if not prev.cancel_event.is_set():
                    return {"ok": False, "error": "已有抢课任务正在等待或执行中，请先停止当前任务"}
                prev_to_wait = prev

        if prev_to_wait is not None:
            prev_to_wait.finished_event.wait(timeout=1.0)

        with self._lock:
            prev = self._active_task
            if prev is not None and not prev.finished_event.is_set():
                return {
                    "ok": False,
                    "error": "上一个抢课任务正在等待教务响应退出，请稍候片刻后再启动新任务",
                }

            task = _GrabTask(task_id=uuid.uuid4().hex[:12])
            self._active_task = task
            self._state = self._empty_state()
            self._state.update(
                task_id=task.task_id,
                status="armed" if effective_epoch - (clean_advance / 1000.0) > now + 0.1 else "prewarming",
                arrangement_rank=arrangement_rank,
                target_jxb_ids=[c.jxb_id for c in targets],
                target_epoch=effective_epoch,
                target_time=_iso_from_epoch(effective_epoch),
                advance_ms=clean_advance,
                max_duration_sec=clean_duration,
                drop_unmatched=bool(drop_unmatched),
                rollback_on_failure=bool(rollback_on_failure),
                max_concurrency=clean_conc,
                current_concurrency=clean_conc,
                started_at=_iso_from_epoch(now),
            )
            if initial_plan is not None:
                self._apply_plan_locked(initial_plan)

            self._append_event_locked(
                phase="system",
                level="info",
                name="定时抢课",
                kch_id="",
                ok=True,
                msg=(
                    f"任务已就绪，预定开抢时间 {self._state['target_time']}"
                    + (f"（提前 {clean_advance}ms 触发）" if clean_advance else "")
                    + f"，持续抗压重试上限 {clean_duration} 秒。"
                ),
            )

            if background:
                thread = threading.Thread(
                    target=self._run_worker,
                    args=(task, targets, initial_plan is not None),
                    name=f"round2-grab-{task.task_id}",
                    daemon=True,
                )
                task.thread = thread
                thread.start()

        if not background:
            self._run_worker(task, targets, initial_plan is not None)

        return {"ok": True, "status": self.get_status()}

    def cancel(self) -> dict[str, Any]:
        task_to_wait: _GrabTask | None = None
        with self._lock:
            task = self._active_task
            if task is None or task.finished_event.is_set():
                return {"ok": True, "status": self.get_status()}
            task.cancel_event.set()
            if self._state["status"] in ("armed", "prewarming", "running", "verifying"):
                self._state["status"] = "cancelling"
                self._append_event_locked(
                    phase="system",
                    level="warn",
                    name="定时抢课",
                    kch_id="",
                    ok=False,
                    msg="已收到停止指令，正在安全中止抢课任务…",
                )
            task_to_wait = task

        # Give an idle armed worker a tiny moment to exit cleanly so callers see "cancelled" immediately
        if task_to_wait is not None and task_to_wait.thread is not None and task_to_wait.thread is not threading.current_thread():
            task_to_wait.finished_event.wait(timeout=0.15)
        return {"ok": True, "status": self.get_status()}

    def _apply_plan_locked(self, plan: dict[str, Any]) -> None:
        self._state["plan"] = plan
        self._state["drops"] = [
            {
                "jxb_id": str(d.get("jxb_id") or ""),
                "do_jxb_id": str(d.get("do_jxb_id") or d.get("jxb_id") or ""),
                "kch_id": str(d.get("kch_id") or ""),
                "kcmc": str(d.get("kcmc") or d.get("jxbmc") or ""),
                "name": str(d.get("jxbmc") or d.get("kcmc") or d.get("kch_id") or ""),
                "is_preset": bool(d.get("is_preset")),
                "reasons": list(d.get("reasons") or []),
                "required_drop": bool(d.get("required_drop", True)),
                "kklxdm": str(d.get("kklxdm") or ""),
                "xkkz_id": str(d.get("xkkz_id") or ""),
                "cxbj": str(d.get("cxbj") or "0"),
                "xxkbj": str(d.get("xxkbj") or "0"),
                "status": "pending",
                "attempts": 0,
                "last_msg": "等待退课",
                "last_code": "",
                "elapsed_ms": 0,
                "had_timeout": False,
            }
            for d in plan.get("to_drop") or []
        ]
        self._state["enrolls"] = [
            {
                "jxb_id": str(e.get("jxb_id") or ""),
                "do_jxb_id": str(e.get("do_jxb_id") or e.get("jxb_id") or ""),
                "kch_id": str(e.get("kch_id") or ""),
                "kcmc": str(e.get("kcmc") or e.get("jxbmc") or ""),
                "name": str(e.get("jxbmc") or e.get("kcmc") or e.get("kch_id") or ""),
                "desire": str(e.get("desire") or "normal"),
                "kklxdm": str(e.get("kklxdm") or ""),
                "xkkz_id": str(e.get("xkkz_id") or ""),
                "fresh_xkkz_id": "",
                "cxbj": str(e.get("cxbj") or "0"),
                "xxkbj": str(e.get("xxkbj") or "0"),
                "blocked_by": list(e.get("blocked_by") or []),
                "status": "pending",
                "attempts": 0,
                "conflict_retries": 0,
                "credit_retries": 0,
                "last_msg": "等待前置退课" if (e.get("blocked_by") or []) else "等待开抢",
                "last_flag": "",
                "elapsed_ms": 0,
                "had_timeout": False,
            }
            for e in plan.get("to_enroll") or []
        ]

    def _append_event_locked(
        self,
        *,
        phase: str,
        level: str,
        name: str,
        kch_id: str,
        ok: bool,
        msg: str,
        elapsed_ms: int = 0,
        wave: int = 0,
    ) -> None:
        events = self._state["events"]
        events.append(
            {
                "ts": _now_hms(),
                "phase": phase,
                "level": level,
                "name": name,
                "kch_id": kch_id,
                "ok": ok,
                "msg": msg,
                "elapsed_ms": int(elapsed_ms or 0),
                "wave": int(wave or 0),
            }
        )
        if len(events) > _MAX_EVENTS:
            del events[: len(events) - _MAX_EVENTS]

    def _run_worker(self, task: _GrabTask, targets: list[CourseClass], has_initial_plan: bool) -> None:
        recovery_token = None
        try:
            bridge = self._get_bridge()
            if not bridge:
                with self._lock:
                    if self._owns_state_locked(task):
                        self._state["status"] = "failed"
                        self._state["error"] = "教务页未就绪"
                        self._state["finished_at"] = _iso_from_epoch(time.time())
                return

            with self._lock:
                if not self._owns_state_locked(task):
                    return
                target_epoch = float(self._state["target_epoch"] or time.time())
                advance_ms = int(self._state["advance_ms"] or 0)
                max_duration_sec = int(self._state["max_duration_sec"] or _DEFAULT_MAX_DURATION_SEC)
                drop_unmatched = bool(self._state["drop_unmatched"])
                rollback_on_failure = bool(self._state["rollback_on_failure"])
                base_concurrency = int(self._state["max_concurrency"] or _DEFAULT_MAX_CONCURRENCY)

            fire_at = target_epoch - (advance_ms / 1000.0)

            def notify_switch(waiting: bool) -> None:
                with self._lock:
                    if not self._owns_state_locked(task):
                        return
                    self._state["waiting_for_backup"] = waiting
                    if waiting:
                        self._append_event_locked(
                            phase="reconcile", level="warn", name="等待备链", kch_id="", ok=False,
                            msg="主站不可用，已暂停提交。正在等待备链，如需登录请进入教务打开本研一体化选课。",
                        )

            recovery = GrabRecovery(
                time.monotonic() + max(0, fire_at - time.time()) + max_duration_sec,
                task.cancel_event, notify_switch,
            )
            recovery_token = grab_recovery.set(recovery)
            prewarm_lead_s = 12.0
            last_keepalive_mono = time.monotonic()
            keepalive_interval_s = random.uniform(42.0, 48.0)

            # Stage 1: Armed countdown with periodic jittered session keep-alive
            while self._can_submit(task):
                remaining_to_prewarm = (fire_at - prewarm_lead_s) - time.time()
                if remaining_to_prewarm <= 0:
                    break
                sleep_s = min(0.5, remaining_to_prewarm)
                task.cancel_event.wait(timeout=max(0.01, sleep_s))
                if not self._can_submit(task):
                    break
                now_mono = time.monotonic()
                if remaining_to_prewarm > 6 and now_mono - last_keepalive_mono >= keepalive_interval_s:
                    last_keepalive_mono = now_mono
                    keepalive_interval_s = random.uniform(42.0, 48.0)
                    self._probe_clock_keepalive(task, bridge)

            if not self._can_submit(task):
                self._finish_cancelled(task)
                return

            # Stage 2: Pre-warm under a hard deadline so T=0 firing is NEVER delayed
            self._prewarm(task, bridge, targets, drop_unmatched, fire_at, has_initial_plan, max_duration_sec)

            if not self._can_submit(task):
                self._finish_cancelled(task)
                return

            # High-precision wait until fire_at
            while self._can_submit(task):
                rem = fire_at - time.time()
                if rem <= 0:
                    break
                if rem > 0.15:
                    task.cancel_event.wait(timeout=min(0.1, rem - 0.05))
                else:
                    time.sleep(min(0.005, rem))

            if not self._can_submit(task):
                self._finish_cancelled(task)
                return

            # Stage 3: High-performance, high-availability wave execution
            run_start_mono = time.monotonic()
            deadline_mono = run_start_mono + max_duration_sec
            recovery.deadline = deadline_mono
            with self._lock:
                if not self._owns_state_locked(task) or task.cancel_event.is_set():
                    self._finish_cancelled(task)
                    return
                self._state["status"] = "running"
                self._append_event_locked(
                    phase="system",
                    level="info",
                    name="开抢触发",
                    kch_id="",
                    ok=True,
                    msg="已到预定时间，开始高速并发退课与选课！",
                )

            self._execute_wave_loop(
                task=task,
                bridge=bridge,
                deadline_mono=deadline_mono,
                base_concurrency=base_concurrency,
            )

            # Stage 4: Optional safe rollback for dropped courses whose replacements all failed
            with self._lock:
                skip_rollback = bool(self._state.get("risk_stopped") or self._state.get("auth_warning"))
            if rollback_on_failure and not skip_rollback and self._can_submit(task):
                self._attempt_rollbacks(task, bridge, deadline_mono)

            grab_elapsed_ms = int(round((time.monotonic() - run_start_mono) * 1000))

            # Final verification has its own short timeout, independent of
            # any unused retry budget.
            grab_recovery.reset(recovery_token)
            recovery_token = None
            # Stage 5: Authoritative ground-truth verification & local state sync
            self._verify_and_finalize(task, bridge, run_start_mono, grab_elapsed_ms)

        except Exception as exc:
            if task.cancel_event.is_set():
                self._finish_cancelled(task)
                return
            with self._lock:
                if self._owns_state_locked(task):
                    self._state["status"] = "failed"
                    self._state["error"] = str(exc)
                    self._state["finished_at"] = _iso_from_epoch(time.time())
                    self._append_event_locked(
                        phase="system",
                        level="err",
                        name="抢课异常",
                        kch_id="",
                        ok=False,
                        msg=f"抢课引擎异常中止：{exc}",
                    )
        finally:
            if recovery_token is not None:
                grab_recovery.reset(recovery_token)
            task.finished_event.set()
            with self._lock:
                if self._active_task is task:
                    self._active_task = None

    def _probe_clock_keepalive(self, task: _GrabTask, bridge: Any) -> None:
        if not self._can_submit(task):
            return
        probe_fn = getattr(bridge, "probe_portal_clock", None)
        if not callable(probe_fn):
            return
        try:
            res = probe_fn()
        except PortalSwitchError:
            raise
        except Exception:
            res = {"ok": False, "error": "教务窗口未响应，暂时无法核实会话"}
        if not isinstance(res, dict):
            return
        with self._lock:
            if not self._owns_state_locked(task) or task.cancel_event.is_set():
                return
            ok = bool(res.get("ok"))
            if ok:
                self._state["auth_warning"] = False
                self._state["server_offset_ms"] = res.get("offset_ms")
                visibility = "后台" if res.get("hidden") else "前台"
                msg = f"{visibility}已选课表查询成功，会话有效"
            else:
                if res.get("auth_expired"):
                    self._state["auth_warning"] = True
                msg = res.get("error") or "无法确认教务会话，请检查教务页"
            self._state["keepalive_warning"] = "" if ok else msg
            self._append_event_locked(
                phase="keepalive", level="info" if ok else "warn", name="会话保活",
                kch_id="", ok=ok, msg=msg, elapsed_ms=int(res.get("rtt_ms") or 0),
            )

    def _prewarm(
        self,
        task: _GrabTask,
        bridge: Any,
        targets: list[CourseClass],
        drop_unmatched: bool,
        fire_at: float,
        has_initial_plan: bool,
        max_duration_sec: int,
    ) -> None:
        now = time.time()
        # Hard prewarm deadline:
        # - Scheduled future fire: finish strictly >= 1.2s BEFORE fire_at so T=0 is never blocked.
        # - Immediate start: bounded to <= 3.5s (or 20% of max_duration_sec) total.
        if fire_at > now + 2.0:
            prewarm_deadline = fire_at - 1.2
        else:
            prewarm_deadline = now + min(3.5, max(1.2, max_duration_sec * 0.2))

        with self._lock:
            if not self._owns_state_locked(task) or task.cancel_event.is_set():
                return
            self._state["status"] = "prewarming"
            self._append_event_locked(
                phase="prewarm",
                level="info",
                name="开抢预热",
                kch_id="",
                ok=True,
                msg="正在校对教务已选课表并预刷新教学班标识…",
            )

        # 1. Refresh live selected courses within strict prewarm budget
        budget_s = prewarm_deadline - time.time()
        if budget_s >= 0.7 and self._can_submit(task):
            req_t = min(3.5, max(0.5, budget_s - 0.2))
            outer_t = min(4.5, max(1.0, budget_s))
            try:
                live_selected = _call_with_optional_kwargs(
                    bridge.fetch_selected_courses,
                    timeout_sec=outer_t,
                    request_timeout_sec=req_t,
                )
                if not isinstance(live_selected, list):
                    raise ValueError("已选课表格式异常")
                plan = build_round2_grab_plan(targets, live_selected, drop_unmatched=drop_unmatched)
                with self._lock:
                    if not self._owns_state_locked(task) or task.cancel_event.is_set():
                        return
                    self._state["auth_warning"] = False
                    self._state["keepalive_warning"] = ""
                    self._apply_plan_locked(plan)
                    self._append_event_locked(
                        phase="prewarm",
                        level="info",
                        name="课表校对",
                        kch_id="",
                        ok=True,
                        msg=f"待退 {len(plan['to_drop'])} 门 · 待选 {len(plan['to_enroll'])} 门 · 保留 {len(plan['keep'])} 门",
                    )
            except (PortalSwitchError, PortalAuthError):
                raise
            except Exception as exc:
                with self._lock:
                    if not self._owns_state_locked(task) or task.cancel_event.is_set():
                        return
                    if not has_initial_plan:
                        fallback_plan = build_round2_grab_plan(targets, [], drop_unmatched=drop_unmatched)
                        self._apply_plan_locked(fallback_plan)
                    self._append_event_locked(
                        phase="prewarm",
                        level="warn",
                        name="预热降级",
                        kch_id="",
                        ok=False,
                        msg=f"预热拉取已选课受阻（{exc}），已沿用预生成方案准时开抢",
                    )
        else:
            with self._lock:
                if not self._owns_state_locked(task) or task.cancel_event.is_set():
                    return
                if not has_initial_plan and self._state["plan"] is None:
                    fallback_plan = build_round2_grab_plan(targets, [], drop_unmatched=drop_unmatched)
                    self._apply_plan_locked(fallback_plan)

        with self._lock:
            if self._state["auth_warning"]:
                raise PortalAuthError("此前登录已失效，预热未能重新确认会话，已停止提交")

        # 2. Pre-resolve fresh do_jxb_id / xkkz_id strictly within remaining prewarm_deadline
        with self._lock:
            if not self._owns_state_locked(task) or task.cancel_event.is_set():
                return
            enroll_items = list(self._state["enrolls"])

        seen_kch: set[str] = set()
        fetch_by_code = getattr(bridge, "fetch_course_classes_by_code", None)
        resolve_one = getattr(bridge, "resolve_fresh_do_jxb_id", None)
        resolved_count = 0

        for item in enroll_items:
            if not self._can_submit(task):
                return
            budget_s = prewarm_deadline - time.time()
            # Hard cutoff: NEVER allow prewarm lookup to overrun prewarm_deadline!
            if budget_s < 0.7:
                break
            kch_id = item["kch_id"]
            jxb_id = item["jxb_id"]
            if not kch_id or kch_id in seen_kch:
                continue
            # Pace prewarm lookups gently (180-260ms jitter) when budget allows so we avoid a read spike before T=0.
            if seen_kch and budget_s >= 1.2:
                pause_s = min(random.uniform(0.18, 0.26), max(0.0, budget_s - 0.85))
                if pause_s > 0.01:
                    task.cancel_event.wait(timeout=pause_s)
                    if not self._can_submit(task):
                        return
                    budget_s = prewarm_deadline - time.time()
                    if budget_s < 0.7:
                        break
            seen_kch.add(kch_id)
            req_t = min(2.5, max(0.5, budget_s - 0.2))
            outer_t = min(3.2, max(1.0, budget_s))
            try:
                by_code: dict[str, dict[str, Any]] = {}
                if callable(fetch_by_code):
                    raw = _call_with_optional_kwargs(
                        fetch_by_code,
                        kch_id,
                        timeout_sec=outer_t,
                        request_timeout_sec=req_t,
                    )
                    if isinstance(raw, dict):
                        by_code = raw
                elif callable(resolve_one):
                    single = resolve_one(kch_id, jxb_id)
                    if isinstance(single, dict) and single:
                        by_code = {jxb_id: single}

                if by_code:
                    with self._lock:
                        if not self._owns_state_locked(task) or task.cancel_event.is_set():
                            return
                        for e in self._state["enrolls"]:
                            fresh = by_code.get(e["jxb_id"])
                            if not isinstance(fresh, dict):
                                continue
                            if fresh.get("do_jxb_id"):
                                e["do_jxb_id"] = str(fresh["do_jxb_id"])
                            if fresh.get("xkkz_id"):
                                e["fresh_xkkz_id"] = str(fresh["xkkz_id"])
                                e["xkkz_id"] = str(fresh["xkkz_id"])
                            if fresh.get("kklxdm"):
                                e["kklxdm"] = str(fresh["kklxdm"])
                            if fresh.get("cxbj"):
                                e["cxbj"] = str(fresh["cxbj"])
                            if fresh.get("xxkbj"):
                                e["xxkbj"] = str(fresh["xxkbj"])
                            resolved_count += 1
            except (PortalSwitchError, PortalAuthError):
                raise
            except Exception:
                continue

        if resolved_count:
            with self._lock:
                if self._owns_state_locked(task) and not task.cancel_event.is_set():
                    self._append_event_locked(
                        phase="prewarm",
                        level="info",
                        name="标识预热",
                        kch_id="",
                        ok=True,
                        msg=f"已预刷新 {resolved_count} 个教学班的实时选课标识，等待整点零延迟触发",
                    )

    def _sync_backup(self, task: _GrabTask, bridge: Any, deadline: float) -> None:
        """Reconcile the existing plan. A switch must never add another drop."""
        generation = getattr(bridge, "backup_generation", 0)
        if not isinstance(generation, int) or generation == task.backup_generation:
            return

        def budget() -> dict[str, float]:
            remaining = deadline - time.monotonic()
            if remaining < 1 or not self._can_submit(task):
                raise PortalSwitchError("备链核对已取消或超时，请核对课表")
            return {"timeout_sec": min(5, remaining), "request_timeout_sec": min(4, remaining - 0.2)}

        selected = bridge.fetch_selected_courses(_strict_ids=True, **budget())
        live = {row["jxb_id"]: row for row in selected}
        if len(live) != len(selected) or not all(live) or any(not row.get("kch_id") for row in selected):
            raise PortalSwitchError("备链已选课表异常，请核对课表")
        with self._lock:
            drops = [dict(d) for d in self._state["drops"]]
            enrolls = [dict(e) for e in self._state["enrolls"]]
            kept = (self._state["plan"] or {}).get("keep", [])
        if any(row["jxb_id"] not in live for row in kept) or any(
            row["jxb_id"] in live and live[row["jxb_id"]]["kch_id"] != row["kch_id"]
            for row in drops + enrolls + kept
        ):
            raise PortalSwitchError("备链课表与已确认方案不符，请核对课表")
        # Confirm every success already reported by JWXT before proceeding.
        if (any(d["jxb_id"] in live for d in drops if d["status"] == "done")
                or any(e["jxb_id"] not in live for e in enrolls if e["status"] == "done")):
            raise PortalSwitchError("主站与备链的选退课结果不一致，已停止，请核对课表")

        fresh = {}
        for item in enrolls:
            key, code = item["jxb_id"], item["kch_id"]
            if item["status"] != "pending" or key in live:
                continue
            if code not in fresh:
                rows = bridge.search_courses(code, max_courses=1, exact_course=code, _strict_ids=True, **budget())
                fresh[code] = {row["jxb_id"]: row for row in rows["classes"]}
                if rows.get("warning") or len(fresh[code]) != len(rows["classes"]):
                    raise PortalSwitchError("备链教学班查询结果不完整，已停止")

        with self._lock:
            if not self._owns_state_locked(task) or task.cancel_event.is_set():
                return
            for kind in ("drops", "enrolls"):
                for item in self._state[kind]:
                    if item["status"] != "pending":
                        continue
                    key, code = item["jxb_id"], item["kch_id"]
                    if (kind == "enrolls" and key in live) or (kind == "drops" and key not in live):
                        item.update(status="done", had_timeout=False, last_msg="已通过备链课表确认生效")
                        continue
                    row = live.get(key) if kind == "drops" else fresh[code].get(key)
                    if not row or row.get("kch_id") != code or not row.get("do_jxb_id"):
                        raise PortalSwitchError("备链无法确认教学班标识，已停止，请核对课表")
                    item["do_jxb_id"] = row["do_jxb_id"]
                    if kind == "enrolls":
                        item["fresh_xkkz_id"] = row["xkkz_id"]
                        for field in ("xkkz_id", "kklxdm", "cxbj", "xxkbj"):
                            item[field] = row[field]
            task.backup_generation = generation
            self._append_event_locked(
                phase="reconcile", level="info", name="备链核对", kch_id="", ok=True,
                msg="主站不可用，已切换备链并核对课表及教学班标识",
            )

    def _execute_wave_loop(
        self,
        *,
        task: _GrabTask,
        bridge: Any,
        deadline_mono: float,
        base_concurrency: int,
    ) -> None:
        last_refresh_by_kch: dict[str, float] = {}
        waves_since_reconcile = 0
        suppressed_congestion_logs = 0
        current_concurrency = max(1, base_concurrency)
        ramping_from_rate_limit = False
        consecutive_auth_waves = 0

        while self._can_submit(task):
            self._sync_backup(task, bridge, deadline_mono)
            remaining_ms = int((deadline_mono - time.monotonic()) * 1000)
            if remaining_ms < 250:
                break

            with self._lock:
                if not self._owns_state_locked(task) or task.cancel_event.is_set():
                    break
                # Fail any enroll whose blocking drop permanently failed
                drop_by_id = {d["jxb_id"]: d for d in self._state["drops"]}
                for e in self._state["enrolls"]:
                    if e["status"] != "pending":
                        continue
                    for b_id in e["blocked_by"]:
                        if drop_by_id.get(b_id, {}).get("status") == "failed_permanent":
                            e["status"] = "failed_permanent"
                            e["last_msg"] = "前置冲突退课失败，无法继续选入"
                            self._append_event_locked(
                                phase="enroll",
                                level="err",
                                name=e["name"],
                                kch_id=e["kch_id"],
                                ok=False,
                                msg=e["last_msg"],
                                wave=self._state["wave_count"],
                            )
                            break

                pending_drops = [d for d in self._state["drops"] if d["status"] == "pending"]
                pending_enrolls = [e for e in self._state["enrolls"] if e["status"] == "pending"]
                if not pending_drops and not pending_enrolls:
                    break

                done_drop_ids = {d["jxb_id"] for d in self._state["drops"] if d["status"] == "done"}
                pending_drop_ids = {d["jxb_id"] for d in pending_drops}
                consec_cong = self._state["consecutive_congestion_waves"]
                not_open_waves = self._state["not_open_waves"]
                consec_val = self._state["consecutive_validation_waves"]
                probe_mode = (
                    consec_cong >= 2
                    or not_open_waves >= 1
                    or consec_val >= 1
                    or consecutive_auth_waves >= 1
                )
                self._state["in_probe_mode"] = probe_mode
                wave_num = self._state["wave_count"] + 1
                self._state["wave_count"] = wave_num

                if probe_mode:
                    if pending_drops:
                        wave_drops = [dict(pending_drops[0])]
                        wave_enrolls = []
                    else:
                        unblocked = [
                            dict(e, blocked_by=[])
                            for e in pending_enrolls
                            if all(b in done_drop_ids for b in e["blocked_by"])
                        ]
                        wave_drops = []
                        wave_enrolls = unblocked[:1]
                    wave_concurrency = 1
                    wave_stagger = 0
                else:
                    wave_drops = [dict(d) for d in pending_drops]
                    wave_enrolls = []
                    for e in pending_enrolls:
                        remaining_blockers = [b for b in e["blocked_by"] if b not in done_drop_ids]
                        if all(b in pending_drop_ids for b in remaining_blockers):
                            wave_enrolls.append({**e, "blocked_by": remaining_blockers})
                    wave_concurrency = max(1, min(base_concurrency, current_concurrency))
                    wave_stagger = _WAVE_STAGGER_MS if len(wave_drops) + len(wave_enrolls) > 1 else 0

                self._state["current_concurrency"] = wave_concurrency
                base_req_timeout = 7500 if self._state["timeout_count"] >= 2 else 5000
                req_timeout_ms = max(500, min(base_req_timeout, remaining_ms))

            # Final ownership/cancel check right before dispatching HTTP requests
            if not self._can_submit(task):
                break

            try:
                wave_res = _call_with_optional_kwargs(
                    bridge.execute_round2_grab_wave,
                    drops=wave_drops,
                    enrolls=wave_enrolls,
                    request_timeout_ms=req_timeout_ms,
                    stagger_ms=wave_stagger,
                    max_concurrency=wave_concurrency,
                    wave_budget_ms=remaining_ms,
                    expected_generation=task.backup_generation,
                )
            except PortalSwitchError:
                raise
            except TimeoutError:
                # The native WebView may still be processing the wave. Never
                # resend a batch solely because its JS callback was late.
                with self._lock:
                    self._state["timeout_count"] += 1
                    self._append_event_locked(
                        phase="wave", level="warn", name="WebView 响应超时",
                        kch_id="", ok=False, wave=wave_num,
                        msg="未收到教务窗口执行结果，保留当前页面并核对已选课表。",
                    )
                self._reconcile_with_live_selected(task, bridge, wave_num, deadline_mono)
                break
            except Exception as exc:
                with self._lock:
                    if not self._owns_state_locked(task):
                        break
                    self._state["congestion_count"] += 1
                    self._state["consecutive_congestion_waves"] += 1
                    self._state["health_state"] = "congested"
                    self._append_event_locked(
                        phase="wave",
                        level="warn",
                        name=f"第 {wave_num} 轮",
                        kch_id="",
                        ok=False,
                        msg=f"请求通道拥堵（{exc}），自动退避重试…",
                        wave=wave_num,
                    )
                    consec_now = self._state["consecutive_congestion_waves"]
                backoff_s = self._next_congestion_backoff(consec_now)
                self._sleep_cancellable(task, backoff_s, deadline_mono)
                continue

            drop_results = list(wave_res.get("drop_results") or [])
            enroll_results = list(wave_res.get("enroll_results") or [])

            any_progress = False
            any_non_congestion = False
            any_404 = False
            any_congestion = False
            any_rate_limit = False
            any_risk_blocked = False
            risk_block_msg = ""
            any_validation_error = False
            any_not_open = False
            any_timeout = False
            any_auth_expired = False
            max_retry_after_ms = 0
            refresh_kch_needed: set[str] = set()
            need_reconcile = False
            circuit_break = False

            with self._lock:
                if not self._owns_state_locked(task):
                    break
                drop_by_id = {d["jxb_id"]: d for d in self._state["drops"]}
                enroll_by_id = {e["jxb_id"]: e for e in self._state["enrolls"]}

                for res in drop_results:
                    if res.get("skipped_wave_halt"):
                        continue
                    jxb_id = str(res.get("jxb_id") or "")
                    item = drop_by_id.get(jxb_id)
                    if not item:
                        continue
                    self._state["total_requests"] += 1
                    item["attempts"] += 1
                    item["elapsed_ms"] = int(res.get("elapsed_ms") or 0)
                    item["last_msg"] = str(res.get("msg") or "")
                    item["last_code"] = str(res.get("code") or "")
                    max_retry_after_ms = max(max_retry_after_ms, int(res.get("retry_after_ms") or 0))

                    if res.get("ok"):
                        item["status"] = "done"
                        item["had_timeout"] = False
                        any_progress = True
                        any_non_congestion = True
                        self._append_event_locked(
                            phase="drop", level="ok", name=item["name"], kch_id=item["kch_id"],
                            ok=True, msg=item["last_msg"] or "退课成功",
                            elapsed_ms=item["elapsed_ms"], wave=wave_num,
                        )
                    elif res.get("risk_blocked"):
                        any_risk_blocked = True
                        risk_block_msg = risk_block_msg or item["last_msg"] or "检测到教务安全拦截/验证码"
                        self._append_event_locked(
                            phase="drop", level="err", name=item["name"], kch_id=item["kch_id"],
                            ok=False, msg=item["last_msg"], elapsed_ms=item["elapsed_ms"], wave=wave_num,
                        )
                    elif res.get("permanent"):
                        item["status"] = "failed_permanent"
                        any_non_congestion = True
                        self._append_event_locked(
                            phase="drop", level="err", name=item["name"], kch_id=item["kch_id"],
                            ok=False, msg=item["last_msg"], elapsed_ms=item["elapsed_ms"], wave=wave_num,
                        )
                    else:
                        if res.get("is_404"):
                            any_404 = True
                            any_congestion = True
                            self._state["http_404_count"] += 1
                            self._state["congestion_count"] += 1
                        elif res.get("rate_limited"):
                            any_rate_limit = True
                            any_congestion = True
                            self._state["rate_limit_count"] += 1
                            self._state["congestion_count"] += 1
                        elif res.get("timed_out"):
                            any_timeout = True
                            any_congestion = True
                            item["had_timeout"] = True
                            self._state["timeout_count"] += 1
                            self._state["congestion_count"] += 1
                        elif res.get("congestion"):
                            any_congestion = True
                            self._state["congestion_count"] += 1
                        elif res.get("not_open_yet"):
                            any_not_open = True
                        elif res.get("auth_expired"):
                            any_auth_expired = True
                            self._state["auth_warning"] = True
                        elif res.get("needs_refresh") or res.get("validation_error"):
                            if res.get("validation_error"):
                                any_validation_error = True
                            else:
                                any_non_congestion = True
                            need_reconcile = True

                still_pending_drops = any(d["status"] == "pending" for d in self._state["drops"])

                for res in enroll_results:
                    if res.get("skipped_waiting_drop") or res.get("skipped_wave_halt"):
                        continue
                    jxb_id = str(res.get("jxb_id") or "")
                    item = enroll_by_id.get(jxb_id)
                    if not item:
                        continue
                    self._state["total_requests"] += 1
                    item["attempts"] += 1
                    item["elapsed_ms"] = int(res.get("elapsed_ms") or 0)
                    item["last_msg"] = str(res.get("msg") or "")
                    item["last_flag"] = str(res.get("flag") or "")
                    max_retry_after_ms = max(max_retry_after_ms, int(res.get("retry_after_ms") or 0))

                    if res.get("ok"):
                        item["status"] = "done"
                        item["had_timeout"] = False
                        any_progress = True
                        any_non_congestion = True
                        self._append_event_locked(
                            phase="enroll", level="ok", name=item["name"], kch_id=item["kch_id"],
                            ok=True, msg=item["last_msg"] or "选课成功",
                            elapsed_ms=item["elapsed_ms"], wave=wave_num,
                        )
                    elif res.get("risk_blocked"):
                        any_risk_blocked = True
                        risk_block_msg = risk_block_msg or item["last_msg"] or "检测到教务安全拦截/验证码"
                        self._append_event_locked(
                            phase="enroll", level="err", name=item["name"], kch_id=item["kch_id"],
                            ok=False, msg=item["last_msg"], elapsed_ms=item["elapsed_ms"], wave=wave_num,
                        )
                    elif res.get("full"):
                        item["status"] = "failed_full"
                        any_non_congestion = True
                        self._append_event_locked(
                            phase="enroll", level="err", name=item["name"], kch_id=item["kch_id"],
                            ok=False, msg=item["last_msg"] or "该教学班已满",
                            elapsed_ms=item["elapsed_ms"], wave=wave_num,
                        )
                    elif res.get("permanent"):
                        item["status"] = "failed_permanent"
                        any_non_congestion = True
                        self._append_event_locked(
                            phase="enroll", level="err", name=item["name"], kch_id=item["kch_id"],
                            ok=False, msg=item["last_msg"], elapsed_ms=item["elapsed_ms"], wave=wave_num,
                        )
                    elif res.get("conflict"):
                        any_non_congestion = True
                        if still_pending_drops:
                            item["last_msg"] = "等待退课生效后重试选入"
                        else:
                            item["conflict_retries"] += 1
                            if item["conflict_retries"] >= 3:
                                item["status"] = "failed_permanent"
                                self._append_event_locked(
                                    phase="enroll", level="err", name=item["name"], kch_id=item["kch_id"],
                                    ok=False, msg=item["last_msg"], elapsed_ms=item["elapsed_ms"], wave=wave_num,
                                )
                            else:
                                need_reconcile = True
                    elif res.get("credit_limit"):
                        any_non_congestion = True
                        if still_pending_drops:
                            item["last_msg"] = "等待退课释放学分后自动重试"
                        else:
                            item["credit_retries"] += 1
                            if item["credit_retries"] >= 2:
                                item["status"] = "failed_permanent"
                                self._append_event_locked(
                                    phase="enroll", level="err", name=item["name"], kch_id=item["kch_id"],
                                    ok=False, msg=item["last_msg"], elapsed_ms=item["elapsed_ms"], wave=wave_num,
                                )
                    else:
                        if res.get("is_404"):
                            any_404 = True
                            any_congestion = True
                            self._state["http_404_count"] += 1
                            self._state["congestion_count"] += 1
                        elif res.get("rate_limited"):
                            any_rate_limit = True
                            any_congestion = True
                            self._state["rate_limit_count"] += 1
                            self._state["congestion_count"] += 1
                        elif res.get("timed_out"):
                            any_timeout = True
                            any_congestion = True
                            item["had_timeout"] = True
                            self._state["timeout_count"] += 1
                            self._state["congestion_count"] += 1
                        elif res.get("congestion"):
                            any_congestion = True
                            self._state["congestion_count"] += 1
                        elif res.get("not_open_yet"):
                            any_not_open = True
                        elif res.get("auth_expired"):
                            any_auth_expired = True
                            self._state["auth_warning"] = True
                        elif res.get("needs_refresh") or res.get("validation_error"):
                            if res.get("validation_error"):
                                any_validation_error = True
                            else:
                                any_non_congestion = True
                            if item["kch_id"]:
                                refresh_kch_needed.add(item["kch_id"])

                still_work = any(d["status"] == "pending" for d in self._state["drops"]) or any(
                    e["status"] == "pending" for e in self._state["enrolls"]
                )

                # Adaptive health, backoff & anti-risk-control circuit breakers:
                # Strict precedence: risk_blocked > auth_expired > rate_limited > validation_error > progress > not_open > congestion
                if any_risk_blocked:
                    reason = risk_block_msg or "检测到教务验证码/安全拦截，已自动熔断保护账号"
                    self._state["risk_stopped"] = True
                    self._state["risk_stop_reason"] = reason
                    self._state["health_state"] = "risk_stopped"
                    self._state["current_concurrency"] = 1
                    self._append_event_locked(
                        phase="wave", level="err", name="风控熔断", kch_id="", ok=False,
                        msg=f"{reason}，已立即停止后续请求，请返回教务页人工确认！", wave=wave_num,
                    )
                    wait_s = 0.0
                    circuit_break = True
                elif any_auth_expired:
                    consecutive_auth_waves += 1
                    self._state["consecutive_congestion_waves"] += 1
                    self._state["health_state"] = "auth_warning"
                    current_concurrency = 1
                    self._state["current_concurrency"] = 1
                    self._state["in_probe_mode"] = True
                    if consecutive_auth_waves >= _MAX_CONSECUTIVE_AUTH_WAVES:
                        reason = "教务登录态连续失效，已自动熔断停止，请重新登录后重试"
                        self._state["risk_stopped"] = True
                        self._state["risk_stop_reason"] = reason
                        self._append_event_locked(
                            phase="wave", level="err", name="登录失效熔断", kch_id="", ok=False,
                            msg=reason, wave=wave_num,
                        )
                        wait_s = 0.0
                        circuit_break = True
                    else:
                        self._append_event_locked(
                            phase="wave", level="err", name=f"第 {wave_num} 轮", kch_id="", ok=False,
                            msg="教务登录态疑似失效，已降为单探针并将在 2 秒后复核（连续失效将自动停止）", wave=wave_num,
                        )
                        wait_s = 2.0 + random.uniform(0.0, 0.4)
                elif any_rate_limit:
                    consecutive_auth_waves = 0
                    self._state["not_open_waves"] = 0
                    self._state["consecutive_validation_waves"] = 0
                    self._state["consecutive_rate_limit_waves"] += 1
                    self._state["consecutive_congestion_waves"] += 1
                    self._state["health_state"] = "rate_limited"
                    ramping_from_rate_limit = True
                    current_concurrency = 1
                    self._state["current_concurrency"] = 1
                    rl_waves = self._state["consecutive_rate_limit_waves"]
                    if rl_waves >= _MAX_CONSECUTIVE_RATE_LIMIT_WAVES:
                        reason = f"连续 {rl_waves} 轮触发教务限流/403/频繁提示，已自动熔断保护账号"
                        self._state["risk_stopped"] = True
                        self._state["risk_stop_reason"] = reason
                        self._state["health_state"] = "risk_stopped"
                        self._append_event_locked(
                            phase="wave", level="err", name="限流熔断", kch_id="", ok=False,
                            msg=f"{reason}，请稍作等待后再操作", wave=wave_num,
                        )
                        wait_s = 0.0
                        circuit_break = True
                    else:
                        base_wait = self._next_backoff(_RATE_LIMIT_BACKOFFS_S, rl_waves)
                        wait_s = max(base_wait, max_retry_after_ms / 1000.0) if max_retry_after_ms > 0 else base_wait
                        ra_hint = f"（遵循 Retry-After {max_retry_after_ms / 1000:.1f}s）" if max_retry_after_ms > 0 else ""
                        self._append_event_locked(
                            phase="wave", level="warn", name=f"第 {wave_num} 轮", kch_id="", ok=False,
                            msg=f"触发教务限流/403/频繁提示{ra_hint}，并发降至 1 并在 {wait_s:.2f}s 后重试（{rl_waves}/{_MAX_CONSECUTIVE_RATE_LIMIT_WAVES}）",
                            wave=wave_num,
                        )
                elif any_validation_error and not any_progress:
                    consecutive_auth_waves = 0
                    self._state["not_open_waves"] = 0
                    self._state["consecutive_rate_limit_waves"] = 0
                    self._state["consecutive_validation_waves"] += 1
                    val_waves = self._state["consecutive_validation_waves"]
                    ramping_from_rate_limit = True
                    current_concurrency = 1
                    self._state["current_concurrency"] = 1
                    self._state["in_probe_mode"] = True
                    if val_waves >= _MAX_CONSECUTIVE_VALIDATION_WAVES:
                        reason = f"连续 {val_waves} 轮触发教务校验/非法访问拦截，已自动熔断停止，请刷新教务页后重试"
                        self._state["risk_stopped"] = True
                        self._state["risk_stop_reason"] = reason
                        self._state["health_state"] = "risk_stopped"
                        self._append_event_locked(
                            phase="wave", level="err", name="校验熔断", kch_id="", ok=False,
                            msg=reason, wave=wave_num,
                        )
                        wait_s = 0.0
                        circuit_break = True
                    else:
                        wait_s = 0.85 + random.uniform(0.0, 0.35)
                        self._append_event_locked(
                            phase="wave", level="warn", name=f"第 {wave_num} 轮", kch_id="", ok=False,
                            msg=f"教务页面校验未通过，切单探针刷新标识并在 {wait_s:.2f}s 后重试（{val_waves}/{_MAX_CONSECUTIVE_VALIDATION_WAVES}）",
                            wave=wave_num,
                        )
                elif any_progress or (probe_mode and any_non_congestion and not any_not_open):
                    if probe_mode and (suppressed_congestion_logs or self._state["not_open_waves"] > 0):
                        msg_hint = (
                            f"教务已放行/恢复正常（此前累计熬过 {suppressed_congestion_logs} 轮拥堵/404），恢复并发补齐！"
                            if suppressed_congestion_logs
                            else "教务已开放放行，立即恢复并发补齐剩余课程！"
                        )
                        self._append_event_locked(
                            phase="wave", level="ok", name="服务恢复", kch_id="", ok=True,
                            msg=msg_hint, wave=wave_num,
                        )
                        suppressed_congestion_logs = 0
                    consecutive_auth_waves = 0
                    self._state["consecutive_congestion_waves"] = 0
                    self._state["not_open_waves"] = 0
                    self._state["consecutive_rate_limit_waves"] = 0
                    self._state["consecutive_validation_waves"] = 0
                    self._state["in_probe_mode"] = False
                    self._state["health_state"] = "healthy"
                    if ramping_from_rate_limit:
                        # Gradual concurrency ramp-up (+1 per clean wave) after rate-limit/validation recovery
                        current_concurrency = min(base_concurrency, current_concurrency + 1)
                        if current_concurrency >= base_concurrency:
                            ramping_from_rate_limit = False
                        wait_s = (0.35 + random.uniform(0.0, 0.15)) if still_work else 0.0
                    else:
                        current_concurrency = base_concurrency
                        wait_s = (0.15 + random.uniform(0.0, 0.08)) if still_work else 0.0
                    self._state["current_concurrency"] = current_concurrency
                elif any_not_open:
                    consecutive_auth_waves = 0
                    self._state["consecutive_congestion_waves"] = 0
                    self._state["consecutive_rate_limit_waves"] = 0
                    self._state["consecutive_validation_waves"] = 0
                    self._state["not_open_waves"] += 1
                    no_waves = self._state["not_open_waves"]
                    self._state["in_probe_mode"] = True
                    self._state["health_state"] = "not_open"
                    wait_s = self._next_backoff(_NOT_OPEN_BACKOFFS_S, no_waves)
                    if no_waves <= 2 or no_waves % 5 == 0:
                        self._append_event_locked(
                            phase="wave", level="info", name=f"第 {wave_num} 轮", kch_id="", ok=False,
                            msg=f"教务提示尚未到开放时间，单探针低频探测中（{int(wait_s * 1000)}ms 后继续）", wave=wave_num,
                        )
                elif any_congestion and not any_non_congestion:
                    consecutive_auth_waves = 0
                    self._state["not_open_waves"] = 0
                    self._state["consecutive_rate_limit_waves"] = 0
                    self._state["consecutive_validation_waves"] = 0
                    self._state["consecutive_congestion_waves"] += 1
                    c = self._state["consecutive_congestion_waves"]
                    self._state["health_state"] = "outage_404" if any_404 else "congested"
                    wait_s = max(self._next_congestion_backoff(c), max_retry_after_ms / 1000.0)
                    if c <= 3 or c % 5 == 0:
                        mode_hint = "单探针轻负载探测" if c >= 2 else "自动退避重试"
                        reason = "网站返回 404" if any_404 else ("请求超时" if any_timeout else "高并发拥堵/5xx")
                        self._append_event_locked(
                            phase="wave", level="warn", name=f"第 {wave_num} 轮", kch_id="", ok=False,
                            msg=f"{reason}，已切入{mode_hint}（{int(wait_s * 1000)}ms 后继续探测）",
                            wave=wave_num,
                        )
                    else:
                        suppressed_congestion_logs += 1
                else:
                    consecutive_auth_waves = 0
                    self._state["consecutive_congestion_waves"] = 0
                    self._state["not_open_waves"] = 0
                    self._state["consecutive_rate_limit_waves"] = 0
                    self._state["consecutive_validation_waves"] = 0
                    self._state["health_state"] = "healthy"
                    if ramping_from_rate_limit:
                        current_concurrency = min(base_concurrency, current_concurrency + 1)
                        if current_concurrency >= base_concurrency:
                            ramping_from_rate_limit = False
                    wait_s = 0.30 + random.uniform(0.0, 0.12)

                self._state["current_backoff_ms"] = int(round(wait_s * 1000))

                has_timed_out_pending = any(
                    d["status"] == "pending" and d["had_timeout"] for d in self._state["drops"]
                ) or any(
                    e["status"] == "pending" and e["had_timeout"] for e in self._state["enrolls"]
                )

            if circuit_break or not still_work:
                break

            confirmed = wave_res.get("confirmed_selected")
            if isinstance(confirmed, list):
                self._reconcile_with_live_selected(task, bridge, wave_num, deadline_mono, confirmed)
                waves_since_reconcile = 0

            # Refresh stale do_jxb_id within remaining deadline
            if refresh_kch_needed and self._can_submit(task):
                self._refresh_stale_enroll_ids(task, bridge, refresh_kch_needed, last_refresh_by_kch, deadline_mono)

            # Reconcile ambiguous timeouts against live selected courses within remaining deadline
            waves_since_reconcile += 1
            if (
                need_reconcile or (has_timed_out_pending and (any_non_congestion or waves_since_reconcile >= 4))
            ) and confirmed is None and self._can_submit(task):
                waves_since_reconcile = 0
                self._reconcile_with_live_selected(task, bridge, wave_num, deadline_mono)

            if wait_s > 0:
                self._sleep_cancellable(task, wait_s, deadline_mono)

    @staticmethod
    def _next_backoff(schedule: tuple[float, ...], consecutive: int) -> float:
        idx = max(0, min(len(schedule) - 1, consecutive - 1))
        base = schedule[idx]
        return base * random.uniform(0.85, 1.15)

    @classmethod
    def _next_congestion_backoff(cls, consecutive: int) -> float:
        return cls._next_backoff(_CONGESTION_BACKOFFS_S, consecutive)

    def _sleep_cancellable(self, task: _GrabTask, seconds: float, deadline_mono: float) -> None:
        remaining = min(seconds, max(0.0, deadline_mono - time.monotonic()))
        if remaining > 0:
            task.cancel_event.wait(timeout=remaining)

    def _refresh_stale_enroll_ids(
        self,
        task: _GrabTask,
        bridge: Any,
        kch_ids: set[str],
        last_refresh_by_kch: dict[str, float],
        deadline_mono: float,
    ) -> None:
        fetch_by_code = getattr(bridge, "fetch_course_classes_by_code", None)
        if not callable(fetch_by_code):
            return
        now_mono = time.monotonic()
        for kch_id in sorted(kch_ids):
            if not self._can_submit(task):
                return
            rem_s = deadline_mono - time.monotonic()
            if rem_s < 1.0:
                return
            if now_mono - last_refresh_by_kch.get(kch_id, -999.0) < 8.0:
                continue
            last_refresh_by_kch[kch_id] = now_mono
            try:
                by_code = _call_with_optional_kwargs(
                    fetch_by_code,
                    kch_id,
                    timeout_sec=min(4.0, rem_s),
                    request_timeout_sec=min(3.0, max(0.8, rem_s - 0.3)),
                )
                if not isinstance(by_code, dict):
                    continue
                with self._lock:
                    if not self._owns_state_locked(task):
                        return
                    for e in self._state["enrolls"]:
                        fresh = by_code.get(e["jxb_id"])
                        if isinstance(fresh, dict):
                            if fresh.get("do_jxb_id"):
                                e["do_jxb_id"] = str(fresh["do_jxb_id"])
                            if fresh.get("xkkz_id"):
                                e["fresh_xkkz_id"] = str(fresh["xkkz_id"])
                                e["xkkz_id"] = str(fresh["xkkz_id"])
                            if fresh.get("kklxdm"):
                                e["kklxdm"] = str(fresh["kklxdm"])
            except PortalSwitchError:
                raise
            except Exception:
                continue

    def _reconcile_with_live_selected(
        self,
        task: _GrabTask,
        bridge: Any,
        wave_num: int,
        deadline_mono: float,
        confirmed: list[dict[str, Any]] | None = None,
    ) -> None:
        rem_s = deadline_mono - time.monotonic()
        if rem_s < 0.8 or not self._can_submit(task):
            return
        try:
            live_selected = confirmed if confirmed is not None else _call_with_optional_kwargs(
                bridge.fetch_selected_courses,
                timeout_sec=min(5.0, rem_s),
                request_timeout_sec=min(3.8, max(0.6, rem_s - 0.2)),
            )
            if not isinstance(live_selected, list):
                return
        except PortalSwitchError:
            raise
        except Exception:
            return

        live_ids = {str(s.get("jxb_id") or "") for s in live_selected if isinstance(s, dict)}
        live_do_by_jxb = {
            str(s.get("jxb_id") or ""): str(s.get("do_jxb_id") or s.get("jxb_id") or "")
            for s in live_selected
            if isinstance(s, dict)
        }
        with self._lock:
            if not self._owns_state_locked(task):
                return
            for d in self._state["drops"]:
                if d["status"] == "pending":
                    if d["jxb_id"] not in live_ids:
                        d["status"] = "done"
                        d["had_timeout"] = False
                        d["last_msg"] = "超时后经实时课表校对确认：退课已生效"
                        self._append_event_locked(
                            phase="reconcile", level="ok", name=d["name"], kch_id=d["kch_id"],
                            ok=True, msg=d["last_msg"], wave=wave_num,
                        )
                    elif live_do_by_jxb.get(d["jxb_id"]):
                        d["do_jxb_id"] = live_do_by_jxb[d["jxb_id"]]
            for e in self._state["enrolls"]:
                if e["status"] == "pending" and e["jxb_id"] in live_ids:
                    e["status"] = "done"
                    e["had_timeout"] = False
                    e["last_msg"] = "超时后经实时课表校对确认：已成功选上"
                    self._append_event_locked(
                        phase="reconcile", level="ok", name=e["name"], kch_id=e["kch_id"],
                        ok=True, msg=e["last_msg"], wave=wave_num,
                    )

    def _attempt_rollbacks(self, task: _GrabTask, bridge: Any, deadline_mono: float) -> None:
        if not self._can_submit(task):
            return
        with self._lock:
            if not self._owns_state_locked(task):
                return
            dropped = [d for d in self._state["drops"] if d["status"] == "done"]
            enrolls = list(self._state["enrolls"])
        if not dropped or not enrolls:
            return

        to_rollback: list[dict[str, Any]] = []
        for d in dropped:
            dependents = [e for e in enrolls if d["jxb_id"] in e["blocked_by"]]
            if dependents and all(e["status"] in ("failed_full", "failed_permanent") for e in dependents):
                to_rollback.append(d)

        if not to_rollback:
            return

        with self._lock:
            if not self._owns_state_locked(task):
                return
            self._append_event_locked(
                phase="rollback",
                level="warn",
                name="安全回滚",
                kch_id="",
                ok=False,
                msg=f"有 {len(to_rollback)} 门退选课程对应的目标新课未选上，尝试自动回滚选回原课程…",
            )

        rollback_payloads = [
            {
                "jxb_id": d["jxb_id"],
                "do_jxb_id": d["do_jxb_id"],
                "kch_id": d["kch_id"],
                "kcmc": d["kcmc"] or d["name"],
                "kklxdm": d.get("kklxdm") or "",
                "xkkz_id": d.get("xkkz_id") or "",
                "fresh_xkkz_id": "",
                "cxbj": d.get("cxbj") or "0",
                "xxkbj": d.get("xxkbj") or "0",
                "blocked_by": [],
            }
            for d in to_rollback
        ]
        by_id = {d["jxb_id"]: d for d in to_rollback}
        # Cap rollback budget tightly so rollback never hangs long after the retry window
        rem_ms = max(2500, min(5000, int((deadline_mono - time.monotonic()) * 1000) or 4000))
        try:
            if task.backup_generation:
                # A successful main-site drop may predate the switch. Never
                # submit its original token to BYXK during a rollback.
                rollback_deadline = time.monotonic() + rem_ms / 1000
                for item in rollback_payloads:
                    remaining = rollback_deadline - time.monotonic()
                    if remaining < 1.5 or not self._can_submit(task):
                        raise PortalSwitchError("备链回选核验超时或已取消")
                    code = item["kch_id"]
                    result = bridge.search_courses(
                        code, max_courses=1, exact_course=code, _strict_ids=True,
                        timeout_sec=remaining, request_timeout_sec=remaining - 0.3,
                    )
                    rows = [row for row in result["classes"] if row["jxb_id"] == item["jxb_id"]]
                    if len(rows) != 1 or not rows[0].get("do_jxb_id"):
                        raise PortalSwitchError("无法确认备链回选标识，请核对课表")
                    item.update(rows[0])
                rem_ms = int((rollback_deadline - time.monotonic()) * 1000)
                if rem_ms < 500 or not self._can_submit(task):
                    raise PortalSwitchError("备链回选核验超时或已取消")
            res = _call_with_optional_kwargs(
                bridge.execute_round2_grab_wave,
                drops=[],
                enrolls=rollback_payloads,
                request_timeout_ms=min(4500, rem_ms),
                stagger_ms=120,
                max_concurrency=2,
                wave_budget_ms=rem_ms,
                expected_generation=task.backup_generation,
            )
            for item in res.get("enroll_results") or []:
                jxb_id = str(item.get("jxb_id") or "")
                orig = by_id.get(jxb_id, {})
                ok = bool(item.get("ok"))
                msg = str(item.get("msg") or ("回滚成功" if ok else "回滚失败"))
                with self._lock:
                    if not self._owns_state_locked(task):
                        return
                    self._state["rollbacks"].append(
                        {
                            "jxb_id": jxb_id,
                            "kch_id": orig.get("kch_id", ""),
                            "name": orig.get("name", jxb_id),
                            "ok": ok,
                            "msg": msg,
                        }
                    )
                    self._append_event_locked(
                        phase="rollback",
                        level="ok" if ok else "err",
                        name=orig.get("name", jxb_id),
                        kch_id=orig.get("kch_id", ""),
                        ok=ok,
                        msg=f"回滚原课：{msg}",
                        elapsed_ms=int(item.get("elapsed_ms") or 0),
                    )
        except Exception as exc:
            with self._lock:
                if self._owns_state_locked(task):
                    self._append_event_locked(
                        phase="rollback", level="err", name="安全回滚", kch_id="", ok=False, msg=f"回滚请求异常：{exc}"
                    )

    def _verify_and_finalize(
        self,
        task: _GrabTask,
        bridge: Any,
        run_start_mono: float,
        grab_elapsed_ms: int,
    ) -> None:
        was_cancelled = task.cancel_event.is_set()
        with self._lock:
            if not self._owns_state_locked(task):
                return
            self._state["status"] = "verifying"

        verify_start_mono = time.monotonic()
        final_selected: list[dict[str, Any]] = []
        verification_ok = False
        verify_error = ""

        try:
            fetched = _call_with_optional_kwargs(
                bridge.fetch_selected_courses,
                timeout_sec=6.0,
                request_timeout_sec=4.5,
            )
            if not isinstance(fetched, list):
                raise ValueError("最终已选课表返回格式异常（非数组）")
            final_selected = fetched
            verification_ok = True
        except Exception as exc:
            verify_error = str(exc)

        verify_elapsed_ms = int(round((time.monotonic() - verify_start_mono) * 1000))
        total_elapsed_ms = int(round((time.monotonic() - run_start_mono) * 1000))

        with self._lock:
            if not self._owns_state_locked(task):
                return

            if verification_ok:
                live_ids = {str(s.get("jxb_id") or "") for s in final_selected if isinstance(s, dict)}
                rolled_back_ok_ids = {
                    str(r.get("jxb_id") or "") for r in self._state["rollbacks"] if r.get("ok")
                }
                # Authoritative bidirectional reconciliation against actual SHU selected table!
                for d in self._state["drops"]:
                    if d["jxb_id"] not in live_ids:
                        if d["status"] == "pending":
                            d["status"] = "done"
                            d["last_msg"] = "最终课表核验：退课已生效"
                        d["had_timeout"] = False
                    elif d["jxb_id"] in rolled_back_ok_ids:
                        # Intentionally re-enrolled by rollback because its replacement was full
                        d["last_msg"] = "已退课并经最终核验确认安全回滚选回"
                        d["had_timeout"] = False
                    else:
                        if d["status"] == "done":
                            d["status"] = "failed_permanent"
                            d["last_msg"] = "最终课表核验：该课程仍在教务已选课表中，退课未生效"
                            self._append_event_locked(
                                phase="verify", level="err", name=d["name"], kch_id=d["kch_id"],
                                ok=False, msg=d["last_msg"],
                            )
                for e in self._state["enrolls"]:
                    if e["jxb_id"] in live_ids:
                        if e["status"] != "done":
                            e["status"] = "done"
                            e["last_msg"] = "最终课表核验：选课已生效"
                        e["had_timeout"] = False
                    else:
                        if e["status"] == "done":
                            e["status"] = "failed_permanent"
                            e["last_msg"] = "最终课表核验：该课程未出现在教务已选课表中，选课未生效"
                            self._append_event_locked(
                                phase="verify", level="err", name=e["name"], kch_id=e["kch_id"],
                                ok=False, msg=e["last_msg"],
                            )
            else:
                # Verification query failed -> mark unconfirmed items as `unverified` so we NEVER falsely report all-OK!
                for d in self._state["drops"]:
                    if d["status"] == "pending" or d["had_timeout"]:
                        d["status"] = "unverified"
                        d["last_msg"] = f"最终课表核验失败，退课状态待确认（{verify_error}）"
                for e in self._state["enrolls"]:
                    if e["status"] == "pending" or e["had_timeout"]:
                        e["status"] = "unverified"
                        e["last_msg"] = f"最终课表核验失败，选课状态待确认（{verify_error}）"
                self._append_event_locked(
                    phase="verify",
                    level="warn",
                    name="最终核验失败",
                    kch_id="",
                    ok=False,
                    msg=f"未能拉取教务最终已选课表（{verify_error}），请手动刷新教务页核对结果！",
                    elapsed_ms=verify_elapsed_ms,
                )

            drops = self._state["drops"]
            enrolls = self._state["enrolls"]
            rollbacks = self._state["rollbacks"]
            kept_total = len((self._state["plan"] or {}).get("keep") or [])
            drop_done = sum(1 for d in drops if d["status"] == "done")
            enroll_done = sum(1 for e in enrolls if e["status"] == "done")
            enroll_full = sum(1 for e in enrolls if e["status"] == "failed_full")
            unverified_count = sum(1 for d in drops if d["status"] == "unverified") + sum(
                1 for e in enrolls if e["status"] == "unverified"
            )
            rollback_done = sum(1 for r in rollbacks if r["ok"])
            risk_stopped = bool(self._state.get("risk_stopped"))
            risk_stop_reason = str(self._state.get("risk_stop_reason") or "")
            all_ok = (
                verification_ok
                and (not was_cancelled)
                and (not risk_stopped)
                and (unverified_count == 0)
                and (drop_done == len(drops))
                and (enroll_done == len(enrolls))
            )

            self._state["summary"] = {
                "ok": all_ok,
                "verified": verification_ok,
                "verify_error": verify_error,
                "unverified_count": unverified_count,
                "risk_stopped": risk_stopped,
                "risk_stop_reason": risk_stop_reason,
                "kept_total": kept_total,
                "drop_total": len(drops),
                "drop_success": drop_done,
                "enroll_total": len(enrolls),
                "enroll_success": enroll_done,
                "enroll_full": enroll_full,
                "rollback_total": len(rollbacks),
                "rollback_success": rollback_done,
                "grab_elapsed_ms": grab_elapsed_ms,
                "verify_elapsed_ms": verify_elapsed_ms,
                "total_elapsed_ms": total_elapsed_ms,
                "wave_count": self._state["wave_count"],
                "http_404_count": self._state["http_404_count"],
                "congestion_count": self._state["congestion_count"],
                "rate_limit_count": self._state["rate_limit_count"],
            }
            self._state["final_selected"] = final_selected
            self._state["status"] = "cancelled" if was_cancelled else "completed"
            self._state["in_probe_mode"] = False
            self._state["finished_at"] = _iso_from_epoch(time.time())
            verify_note = (
                f" · 核验 {verify_elapsed_ms / 1000:.2f}s"
                if verification_ok
                else f" · 最终核验失败（待核验 {unverified_count} 项）"
            )
            prefix = (
                "已手动停止"
                if was_cancelled
                else (f"风控熔断停止（{risk_stop_reason}）" if risk_stopped else "抢课完成")
            )
            self._append_event_locked(
                phase="system",
                level="ok" if all_ok else "warn",
                name="抢课结束",
                kch_id="",
                ok=all_ok,
                msg=(
                    f"{prefix}：保留 {kept_total} 门 · "
                    f"退课 {drop_done}/{len(drops)} · 选课 {enroll_done}/{len(enrolls)}"
                    + (f"（{enroll_full} 门已满）" if enroll_full else "")
                    + f" · 共 {self._state['wave_count']} 轮 · 执行 {grab_elapsed_ms / 1000:.2f}s{verify_note}"
                ),
                elapsed_ms=total_elapsed_ms,
            )

        if self._on_complete is not None and verification_ok:
            try:
                self._on_complete(final_selected)
            except Exception:
                pass

    def _finish_cancelled(self, task: _GrabTask) -> None:
        with self._lock:
            if not self._owns_state_locked(task):
                return
            self._state["status"] = "cancelled"
            self._state["in_probe_mode"] = False
            self._state["finished_at"] = _iso_from_epoch(time.time())
            self._append_event_locked(
                phase="system",
                level="warn",
                name="定时抢课",
                kch_id="",
                ok=False,
                msg="抢课任务已取消，请核对已选课表。",
            )
