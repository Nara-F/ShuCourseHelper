"""Move one SHU WebView to BYXK through the school's own SSO and course menu."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

SHU_PORTAL_URL = "https://jwxt.shu.edu.cn/"
SHU_BACKUP_URL = "https://byxk.shu.edu.cn/"
SHU_XK_PATH_KEYWORD = "zzxkyzb_cxZzxkYzbIndex.html"
COURSE_PATH = f"/jwglxt/xsxk/{SHU_XK_PATH_KEYWORD}"
ORIGINS = (SHU_PORTAL_URL.rstrip("/"), SHU_BACKUP_URL.rstrip("/"))
BACKUP_LOGIN = SHU_BACKUP_URL + "sso/shulogin"
_MENU_PATH = "/jwglxt/xtgl/index_initMenu.html"


def primary_entry(url: str) -> bool:
    try:
        page = urlsplit(url)
    except ValueError:
        return False
    return (
        page.scheme in ("http", "https") and page.netloc == "jwxt.shu.edu.cn"
        and page.path in ("", "/", "/sso/shulogin", _MENU_PATH, COURSE_PATH)
    )


class PortalAuthError(RuntimeError):
    """The authenticated endpoint explicitly requested a new login."""


class PortalSwitchError(RuntimeError):
    """A task may not carry on using the old page's enrollment identifiers."""


@dataclass
class GrabRecovery:
    deadline: float
    cancelled: threading.Event
    notify: Callable[[bool], None]


# Only the worker may spend its task budget on SSO. Concurrent UI queries
# and ordinary manual operations retain their own request timeouts.
grab_recovery: ContextVar[GrabRecovery | None] = ContextVar("grab_recovery", default=None)


# A bare course URL can render an empty shell. Let SHU construct its own
# navigation parameters. Never copy a ticket, cookie or URL from the main site.
_BACKUP_STEP = f"""
(() => {{
  const origin = {json.dumps(ORIGINS[1])};
  const course = {json.dumps(COURSE_PATH)};
  const menu = {json.dumps(_MENU_PATH)};
""" + r"""
  if (location.origin === 'http://byxk.shu.edu.cn' &&
      [menu, course].includes(location.pathname)) {
    location.replace(origin + location.pathname + location.search);
    return null;
  }
  if (location.origin !== origin || document.readyState === 'loading') return null;
  if (location.pathname === menu && !window.__shuBackupOpening) {
    const links = Array.from(document.querySelectorAll('a,button,[data-gnmkdm],#N253512'));
    const entry = links.find(el => el.id === 'N253512' || el.getAttribute('data-gnmkdm') === 'N253512')
      || links.find(el => el.getAttribute('onclick')?.includes('N253512'))
      || links.find(el => el.textContent.replace(/\s/g, '') === '本研一体化选课');
    if (entry) {
      window.__shuBackupOpening = true;
      entry.click();
    }
  }
  if (location.pathname !== course) return null;
  const read = id => document.getElementById(id)?.value || '';
  if (!read('xkxnm') || !read('xkxqm') || !read('xkkz_id')) return null;
  return JSON.stringify([read('xkxnm'), read('xkxqm'), read('xkkz_id'), read('xklc'),
                         read('xh') || read('xh_id') || read('sessionUserKey')]);
})()
"""

_PRIMARY_CONTEXT = f"""
(() => {{
  if (location.origin !== {json.dumps(ORIGINS[0])} || location.pathname !== {json.dumps(COURSE_PATH)})
    return null;
  const read = id => document.getElementById(id)?.value || '';
  return JSON.stringify([read('xkxnm'), read('xkxqm'), read('xkkz_id'), read('xklc'),
                         read('xh') || read('xh_id') || read('sessionUserKey')]);
}})()
"""


class Round2Failover:
    def __init__(self, pane: Any, enabled: Callable[[], bool]):
        self.pane = pane
        self.enabled = enabled
        # Navigation destroys the JS context. Don't switch under an in-flight wave.
        self.lock = threading.RLock()
        self.generation = 0
        self._last_generation = 0
        self._primary_context: list[str] | None = None
        self._backup_context: str | None = None

    def _restore_primary(self) -> None:
        if not self.generation:
            return
        current = json.loads(self.pane.evaluate_js(_PRIMARY_CONTEXT) or "null")
        if not current or not all(current[:3]) or current != self._primary_context:
            raise PortalSwitchError("主站账号、学期或轮次已变化，请重新核对课表")
        self.generation = 0
        self._backup_context = None
        self._primary_context = None

    def dispatch(
        self, portal: Any, script: str, timeout: float, *, read_only: bool, expected_generation: int | None,
        confirm_primary: Callable[[float], object], selected_query: bool,
    ) -> Any:
        deadline = time.monotonic() + timeout
        with self.lock:
            if expected_generation is not None and expected_generation != self.generation:
                raise PortalSwitchError("教务站点已切换，需重新核对课表")
            if self.generation and not read_only:
                self.check_backup()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise PortalSwitchError("等待教务请求超时，未提交操作")
            # A native script timeout says nothing about the HTTP response.
            # Keep the page alive so the engine can reconcile uncertain writes.
            result = portal.evaluate_async_js(script, remaining)
            if (self.generation and selected_query and isinstance(result, dict)
                    and result.get("onPrimary") and result.get("ok") and not result.get("primaryFailure")):
                # A fresh main-site roster after manual navigation supersedes
                # stale BYXK state. Old waves still fail the generation guard.
                self._restore_primary()
            if not isinstance(result, dict) or not result.get("primaryFailure"):
                return result
            data = result.get("data") or {}
            if isinstance(data, dict):
                outcomes = data.get("drop_results", []) + data.get("enroll_results", [])
                protected = ("risk_blocked", "rate_limited", "auth_expired", "validation_error", "not_open_yet")
                if any(row.get(k) for row in outcomes for k in protected):
                    return result

            # An overloaded endpoint or expired search budget does not establish
            # an outage. Confirm independently before destroying the live page.
            recovery = grab_recovery.get()
            budget = min(4.0, recovery.deadline - time.monotonic()) if recovery else 4.0
            if budget < 1 or (recovery and recovery.cancelled.is_set()):
                return result
            check = confirm_primary(budget)
            if not isinstance(check, dict) or not check.get("primaryFailure"):
                if isinstance(check, dict) and check.get("ok") and check.get("onPrimary"):
                    if selected_query:
                        self._restore_primary()
                        return check
                    if isinstance(data, dict) and "enroll_results" in data:
                        data["confirmed_selected"] = check["data"]["selected"]
                elif not read_only:
                    raise PortalSwitchError("主站请求异常，无法核对提交结果，已保留当前页面，请检查登录和课表")
                return result

            deadline = max(deadline, time.monotonic() + min(6, timeout))
            if recovery:
                recovery.notify(True)
            try:
                self.switch(deadline - time.monotonic())
            finally:
                if recovery:
                    recovery.notify(False)
            if recovery:
                if recovery.cancelled.is_set() or time.monotonic() >= recovery.deadline:
                    raise PortalSwitchError("备链等待已取消或超时，请核对课表")
                # SSO may have outlived the original request. A read can be
                # replayed once, but a write must go through reconciliation.
                deadline = min(recovery.deadline, time.monotonic() + timeout)
            # A batch may have partially succeeded. Reconcile it in the engine.
            if not read_only:
                if isinstance(data, dict) and "enroll_results" in data:
                    return result
                raise PortalSwitchError("主站提交结果未确认，已切换备链，请先核对课表")
            remaining = deadline - time.monotonic()
            if remaining < 0.2:
                raise PortalSwitchError("备链已就绪，本次查询超时，请重试")
            return portal.evaluate_async_js(script, remaining)

    def check_backup(self) -> None:
        if not self._backup_context:
            raise PortalSwitchError("无法确认备链账号，请核对登录和课表")
        script = _PRIMARY_CONTEXT.replace(ORIGINS[0], ORIGINS[1])
        if self.pane.evaluate_js(script) != self._backup_context:
            raise PortalSwitchError("备链页面、账号或轮次已变化，请重新核对课表")

    def switch(self, timeout: float) -> None:
        try:
            previous = json.loads(self.pane.evaluate_js(_PRIMARY_CONTEXT) or "null")
            if not previous or not all(previous[:3]):
                raise PortalSwitchError("主站选课页已变化，请重新进入二轮选课")
            recovery = grab_recovery.get()
            deadline = recovery.deadline if recovery else time.monotonic() + min(timeout, 12.0)
            if recovery and time.monotonic() >= deadline:
                raise PortalSwitchError("任务时间已用尽，请核对课表")
            if recovery and (not previous[4] or recovery.cancelled.is_set()):
                raise PortalSwitchError("抢课已取消或无法确认主站账号，请核对课表")
            self._backup_context = None
            self._primary_context = previous
            self._last_generation += 1
            self.generation = self._last_generation
            self.pane.open_backup()
            interval = 0.15
            while time.monotonic() < deadline:
                if recovery:
                    delay = min(interval, max(0, deadline - time.monotonic()))
                    if recovery.cancelled.wait(delay):
                        raise PortalSwitchError("已取消备链等待，请核对课表")
                    if time.monotonic() >= deadline:
                        break
                    interval = min(1.0, interval * 1.4)
                else:
                    time.sleep(interval)
                try:
                    snapshot = self.pane.evaluate_js(_BACKUP_STEP)
                    current = json.loads(snapshot or "null")
                except Exception:
                    # WebKit/WebView2 can discard evaluations during a redirect.
                    continue
                if not current:
                    continue
                if current[:4] != previous[:4] or (previous[4] and current[4] != previous[4]):
                    raise PortalSwitchError("备链账号、学期或选课轮次不一致，已停止，请核对课表")
                if previous[4]:
                    self._backup_context = snapshot
                return
            raise PortalSwitchError("主站不可用，备链未就绪，请进入教务完成登录并打开本研一体化选课")
        except PortalSwitchError:
            raise
        except Exception as exc:
            raise PortalSwitchError("备链切换失败，请进入教务核对登录和选课页面") from exc


# Observe transport failures, never business messages such as a rejected course.
# The wave supplies its own body and knows which aborts were intentional.
JS_OBSERVE_PRIMARY = r"""
let primaryFailure = false;
let protectedResponse = false;
const protect = /登录|身份认证|newsso\.shu|loginForm|验证码|人机验证|安全验证|校验失败|访问被拒绝|拦截|频繁|限流|captcha|access denied|too many requests|rate\s*limit|web application firewall|尚未开放|未到选课/i;
const unavailable = /(?:\b(?:404|408|5\d\d)\b|not found|bad gateway|gateway timeout|service unavailable|internal server error|系统维护|服务不可用|系统繁忙|服务器繁忙|系统拥堵)/i;
function observeResponse(resp, body = '') {
  if (!onPrimary) return;
  if (resp.redirected || resp.type === 'opaqueredirect' || [401, 403, 429].includes(resp.status)
      || resp.headers?.get?.('Retry-After') || protect.test(body)) {
    protectedResponse = true;
    return;
  }
  if (resp.status === 404 || resp.status === 408 || resp.status >= 500
      || (body.trimStart().startsWith('<') && !body.includes('formlist') && unavailable.test(body.slice(0, 1500)))) {
    primaryFailure = true;
  }
}
const portalFetch = !onPrimary ? (...args) => fetch(...args) : async (url, options) => {
  try {
    const resp = await fetch(url, options);
    const html = resp.headers?.get?.('Content-Type')?.includes('text/html');
    const inspect = options.method !== 'HEAD' && (!resp.ok || html);
    const text = inspect && resp.clone ? await resp.clone().text() : '';
    observeResponse(resp, text);
    return resp;
  } catch (err) {
    if (options.signal?.aborted || ['TypeError', 'AbortError', 'TimeoutError', 'NetworkError'].includes(err?.name))
      primaryFailure = true;
    throw err;
  }
};
"""
