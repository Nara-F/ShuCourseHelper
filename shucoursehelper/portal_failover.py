"""Move one SHU WebView to BYXK through the school's own SSO and course menu."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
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


class PortalSwitchError(RuntimeError):
    """A task may not carry on using the old page's enrollment identifiers."""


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
        self._backup_context: str | None = None

    def dispatch(
        self, portal: Any, script: str, timeout: float, *, read_only: bool, expected_generation: int | None,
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
            try:
                result = portal.evaluate_async_js(script, remaining)
            except TimeoutError:
                # A native WebView timeout has no response record. Check that
                # the main document still exists before attempting recovery.
                if self.generation or not self.pane.evaluate_js(_PRIMARY_CONTEXT):
                    raise
                result = {"primaryFailure": True}
                deadline = time.monotonic() + min(6, timeout)
            if not isinstance(result, dict) or not result.get("primaryFailure"):
                return result
            data = result.get("data") or {}
            if isinstance(data, dict):
                outcomes = data.get("drop_results", []) + data.get("enroll_results", [])
                protected = ("risk_blocked", "rate_limited", "auth_expired", "validation_error", "not_open_yet")
                if any(row.get(k) for row in outcomes for k in protected):
                    return result

            # The clock probe can consume nearly its whole budget on a dead
            # main site. Give SSO its own bounded recovery window for reads.
            if read_only:
                deadline = max(deadline, time.monotonic() + min(6, timeout))
            self.switch(deadline - time.monotonic())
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
            deadline = time.monotonic() + min(timeout, 12.0)
            self._backup_context = None
            self.generation += 1
            self.pane.open_backup()
            while time.monotonic() < deadline:
                time.sleep(0.15)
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
