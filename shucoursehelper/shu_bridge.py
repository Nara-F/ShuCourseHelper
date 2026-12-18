from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from .portal_failover import (
    COURSE_PATH as _COURSE_SELECTION_PATH, JS_OBSERVE_PRIMARY, ORIGINS, SHU_PORTAL_URL,
    SHU_XK_PATH_KEYWORD, PortalAuthError, PortalSwitchError, Round2Failover,
)
from .schedule_parser import SCHEDULE_SEGMENT_PATTERN, WEEKDAY_MAP


def restorable_portal_url(portal_url: str, page_url: str) -> str | None:
    """Return a read-only portal entry URL with only the course module identifier."""
    try:
        portal = urlsplit(portal_url)
        page = urlsplit(page_url)
    except ValueError:
        return None

    if portal.scheme not in {"http", "https"} or not portal.netloc:
        return None
    if (page.scheme, page.netloc) != (portal.scheme, portal.netloc):
        return None

    path = page.path or "/"
    if path not in {portal.path or "/", _COURSE_SELECTION_PATH}:
        return None

    query = ""
    if path == _COURSE_SELECTION_PATH:
        modules = parse_qs(page.query).get("gnmkdm", [])
        if len(modules) == 1 and re.fullmatch(r"[A-Za-z0-9_-]{1,32}", modules[0]):
            query = urlencode({"gnmkdm": modules[0]})
    return urlunsplit((portal.scheme, portal.netloc, path, query, ""))


# Injected on SHU portal loads so target="_blank" / window.open stays inside the embedded WebView.
JS_PATCH_NAVIGATION = r"""
(function() {
  if (window.__SHU_HELPER_NAV_PATCHED__) return true;
  window.__SHU_HELPER_NAV_PATCHED__ = true;

  const origOpen = window.open;
  window.open = function(url, target, features) {
    if (url && typeof url === 'string' && !url.startsWith('javascript:')) {
      window.location.href = url;
      return window;
    }
    return origOpen ? origOpen.apply(window, arguments) : null;
  };

  document.addEventListener('click', function(ev) {
    const a = ev.target && ev.target.closest ? ev.target.closest('a[target="_blank"]') : null;
    if (a && a.href && !a.href.startsWith('javascript:')) {
      a.removeAttribute('target');
    }
  }, true);

  return true;
})();
"""

JS_CHECK_STATUS = r"""
(function() {
  const href = location.href || '';
  const title = document.title || '';
  const xnmEl = document.getElementById('xkxnm');
  const xqmEl = document.getElementById('xkxqm');
  const xkkzEl = document.getElementById('xkkz_id');
  const isXkPage = Boolean(xnmEl && xqmEl && xkkzEl && xnmEl.value && xqmEl.value && xkkzEl.value);
  const gnmkdm = new URLSearchParams(location.search).get('gnmkdm')
    || (document.getElementById('gnmkdmKey') && document.getElementById('gnmkdmKey').value)
    || 'N253512';
  return JSON.stringify({
    url: href,
    title: title,
    ready: isXkPage,
    xnm: xnmEl ? xnmEl.value : '',
    xqm: xqmEl ? xqmEl.value : '',
    xkxnmc: (document.getElementById('xkxnmc') || {}).value || '',
    xkxqmc: (document.getElementById('xkxqmc') || {}).value || '',
    xklcmc: (document.getElementById('xklcmc') || {}).value || '',
    xkkssj: (document.getElementById('xkkssj') || {}).value || '',
    xkjssj: (document.getElementById('xkjssj') || {}).value || '',
    gnmkdm: gnmkdm,
    visibleRowCount: document.querySelectorAll('tr.body_tr').length,
    selectedPanelCount: document.querySelectorAll('.outer_xkxx_list').length
  });
})();
"""

JS_SCAN_VISIBLE_PAGE = r"""
(function() {
  const clean = (el) => ((el && el.textContent) || '').replace(/\s+/g, ' ').trim();
  const readVal = (el) => {
    if (!el) return '';
    const v = (el.tagName === 'INPUT' || el.tagName === 'SELECT' || el.tagName === 'TEXTAREA')
      ? el.value
      : el.textContent;
    return String(v || '').replace(/\s+/g, ' ').trim();
  };
  const cleanMulti = (el) => ((el && (el.innerText || el.textContent)) || '')
    .split('\n').map(s => s.trim()).filter(Boolean).join('\n');
  const posInt = (...vals) => {
    for (const v of vals) {
      const n = parseInt(String(v ?? '').trim(), 10);
      if (Number.isFinite(n) && n > 0) return n;
    }
    return 0;
  };
  const nonNegInt = (...vals) => {
    for (const v of vals) {
      const m = String(v ?? '').trim().match(/^\d+/);
      if (m) return parseInt(m[0], 10);
    }
    return 0;
  };

  const rows = document.querySelectorAll('tr.body_tr');
  const out = [];
  for (let i = 0; i < rows.length; i++) {
    const row = rows[i];
    const panel = row.closest('.panel');
    const rawId = row.id ? row.id.replace(/^tr_/, '') : '';
    const jxb_id = rawId || readVal(row.querySelector('.jxb_id')) || clean(row.querySelector('td:first-child'));
    const do_jxb_id = readVal(row.querySelector('.do_jxb_id')) || jxb_id;
    const kch_id = readVal(row.querySelector('.kch_id'))
      || readVal(panel && panel.querySelector('.kch_id, input[name="kch_id"]'))
      || ((panel && panel.id ? panel.id.replace(/^panel_/, '') : '').trim());
    if (!jxb_id || !kch_id) continue;

    const kcmcRaw = clean(panel && panel.querySelector('.kcmc a')) || clean(row.querySelector('.jxbmc')).replace(/-\d+$/, '');
    const jxbmc = clean(row.querySelector('.jxbmc')) || kcmcRaw;
    const credits = parseFloat(readVal(row.querySelector('.jxbxf')) || '0') || 0;
    const teacher = clean(row.querySelector('.jsxm'));
    const teacher_title = clean(row.querySelector('.jszc'));
    const tOnclick = (row.querySelector('.jsxmzc a') && row.querySelector('.jsxmzc a').getAttribute('onclick')) || '';
    const m = tOnclick.match(/showTeacherInfo\(\s*'([^']+)'/);
    const teacher_id = m ? m[1] : '';
    const schedule_text = cleanMulti(row.querySelector('.sksj'));
    const location = cleanMulti(row.querySelector('.jxdd'));
    const college = clean(row.querySelector('.kkxymc'));
    const campus = clean(row.querySelector('.xqumc'));
    const remark = clean(row.querySelector('.xkbz'));
    const teaching_mode = clean(row.querySelector('.jxms'));

    let ratioMatch = clean(row.querySelector('.rsxx')).match(/(\d+)\s*\/\s*(\d+)/);
    if (!ratioMatch) {
      const tds = row.querySelectorAll('td');
      for (let ti = 0; ti < tds.length; ti++) {
        const tm = clean(tds[ti]).match(/^(\d+)\s*\/\s*(\d+)$/);
        if (tm) { ratioMatch = tm; break; }
      }
    }
    const ref_enrolled = nonNegInt(
      readVal(row.querySelector('.rsxx .jxbrs')),
      readVal(row.querySelector('.jxbrs')),
      ratioMatch && ratioMatch[1]
    );
    const capacity = posInt(
      readVal(row.querySelector('.rsxx .jxbrl')),
      readVal(row.querySelector('.jxbrl')),
      readVal(row.querySelector('.zrl')),
      readVal(row.querySelector('.rl')),
      ratioMatch && ratioMatch[2]
    );

    const kklxdm = readVal(row.querySelector('.kklxdm')) || ((document.getElementById('kklxdm') || {}).value || '');
    const xkkz_id = (document.getElementById('xkkz_id') || {}).value || '';
    const cxbj = (document.getElementById('cxbj_' + kch_id) || {}).value || '0';
    const xxkbj = (document.getElementById('xxkbj_' + kch_id) || {}).value || '0';

    out.push({
      jxb_id, do_jxb_id, kch_id, kcmc: kcmcRaw, jxbmc, credits,
      teacher, teacher_title, teacher_id, schedule_text, location,
      campus, college, remark, teaching_mode, capacity, ref_enrolled,
      kklxdm, xkkz_id, cxbj, xxkbj, source: 'page_scan'
    });
  }
  return JSON.stringify({ ok: true, classes: out });
})();
"""


class ShuPortalBridge:
    """Execute same-origin requests in the embedded SHU view."""

    def __init__(self, portal: Any, *, failover: Round2Failover | None = None) -> None:
        self.portal = portal
        self.failover = failover

    @property
    def backup_generation(self) -> int:
        return self.failover.generation if self.failover else 0

    def _eval_json(self, js_code: str) -> dict[str, Any]:
        raw = self.portal.evaluate_js(js_code)
        if raw is None:
            return {}
        if isinstance(raw, dict):
            return raw
        if isinstance(raw, str):
            return json.loads(raw)
        return {}

    def _run_async_job(
        self,
        async_body_js: str,
        timeout_sec: float = 30.0,
        *,
        request_timeout_sec: float = 0,
        _strict_ids: bool = False,
        read_only: bool = False,
        clock_probe: bool = False,
        selected_query: bool = False,
        expected_generation: int | None = None,
    ) -> dict[str, Any]:
        route = self.failover
        enabled = bool(route and route.enabled())
        script = self._job_script(async_body_js, enabled and not clock_probe, request_timeout_sec, _strict_ids)
        if enabled and route:
            result = route.dispatch(
                self.portal, script, timeout_sec, read_only=read_only, expected_generation=expected_generation,
                confirm_primary=self._confirm_primary, selected_query=selected_query,
            )
        else:
            result = self.portal.evaluate_async_js(script, timeout_sec)
        if not isinstance(result, dict) or not result.get("ok"):
            message = result.get("error") if isinstance(result, dict) else None
            if isinstance(result, dict) and result.get("authExpired"):
                raise PortalAuthError("教务登录已失效，请进入教务重新登录并打开本研一体化选课")
            raise RuntimeError(message or "WebView 异步执行失败")
        data = result.get("data")
        return data if isinstance(data, dict) else {"result": data}

    def _confirm_primary(self, timeout: float) -> object:
        # Same-origin read only. Bypass dispatch so this check cannot recurse.
        script = self._job_script(
            "if (!onPrimary) throw Error('主站页面已变化');" + self._selected_body(),
            True, timeout - 0.3, False,
        )
        return self.portal.evaluate_async_js(script, timeout)

    @staticmethod
    def _job_script(async_body_js: str, enabled: bool, request_timeout_sec: float, _strict_ids: bool) -> str:
        return f"""
            const onPrimary = {json.dumps(enabled)} && location.origin === {json.dumps(ORIGINS[0])}
              && location.pathname === {json.dumps(_COURSE_SELECTION_PATH)};
            {JS_OBSERVE_PRIMARY}
            const requestTimeout = {round(request_timeout_sec * 1000)};
            let fallbackTimer;
            let requestSignal;
            const unavailableNow = () => (primaryFailure || (onPrimary && requestSignal?.aborted)) && !protectedResponse;
            try {{
              if (requestTimeout) {{
                if (typeof AbortSignal.timeout === 'function') {{
                  requestSignal = AbortSignal.timeout(requestTimeout);
                }} else {{
                  const controller = new AbortController();
                  fallbackTimer = setTimeout(() => controller.abort(), requestTimeout);
                  requestSignal = controller.signal;
                }}
              }}
              const data = await (async function() {{
                const strictIds = {json.dumps(_strict_ids)};
                if (strictIds && (location.origin !== {json.dumps(ORIGINS[1])} ||
                    location.pathname !== {json.dumps(_COURSE_SELECTION_PATH)} ||
                    !document.getElementById('xkkz_id')?.value)) throw Error('备链选课页面已变化');
                {async_body_js}
              }})();
              return {{ ok: true, data, onPrimary, primaryFailure: primaryFailure && !protectedResponse }};
            }} catch (error) {{
              const message = requestSignal?.aborted
                ? '教务查询超时，请稍后重试'
                : error?.message || String(error);
              return {{ ok: false, error: message, authExpired: Boolean(error?.authExpired),
                       primaryFailure: !error?.authExpired && unavailableNow() }};
            }} finally {{
              if (fallbackTimer !== undefined) clearTimeout(fallbackTimer);
            }}
            """

    def get_status(self) -> dict[str, Any]:
        try:
            data = self._eval_json(JS_CHECK_STATUS)
            return {
                "connected": bool(data.get("url") and data["url"] != "about:blank"),
                "ready": bool(data.get("ready")),
                **data,
            }
        except Exception as exc:
            return {
                "connected": False,
                "ready": False,
                "error": str(exc),
            }

    def reload_portal(self) -> None:
        self.portal.reload()

    def scan_visible_page(self) -> list[dict[str, Any]]:
        res = self._eval_json(JS_SCAN_VISIBLE_PAGE)
        return list(res.get("classes") or [])

    def fetch_breakdown(self, kch_id: str, jxb_id: str) -> dict[str, Any]:
        body_js = f"""
        const xnm = (document.getElementById('xkxnm') || {{}}).value || '';
        const xqm = (document.getElementById('xkxqm') || {{}}).value || '';
        const gnmkdm = new URLSearchParams(location.search).get('gnmkdm')
          || (document.getElementById('gnmkdmKey') || {{}}).value || 'N253512';
        if (!xnm || !xqm) throw new Error('请先在教务页进入“本研一体化选课”页面');

        const url = '/jwglxt/xkgl/common_cxJxbrsmxIndex.html?time=' + Date.now()
          + '&gnmkdm=' + encodeURIComponent(gnmkdm);
        const params = new URLSearchParams({{
          kch_id: {json.dumps(kch_id)},
          jxb_id: {json.dumps(jxb_id)},
          xnm: xnm,
          xqm: xqm
        }});
        const resp = await portalFetch(url, {{
          method: 'POST',
          credentials: 'same-origin',
          signal: requestSignal,
          headers: {{
            'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
            'X-Requested-With': 'XMLHttpRequest'
          }},
          body: params.toString()
        }});
        if (!resp.ok) throw new Error('HTTP ' + resp.status);
        const html = await resp.text();
        if (html.indexOf('formlist') < 0) {{
          observeResponse(resp, html);
          throw new Error('返回不含人数明细表（可能登录已超时，请重新登录教务）');
        }}

        const doc = new DOMParser().parseFromString(html, 'text/html');
        const trs = doc.querySelectorAll('table.formlist tr');
        const tiers = [];
        let preset_count = 0, plan_count = 0, senior_count = 0, other_count = 0, total_real = 0;
        let hasTotal = false;
        let my_tier = '';

        for (let i = 0; i < trs.length; i++) {{
          const cells = trs[i].querySelectorAll('td, th');
          if (cells.length < 2) continue;
          const label = (cells[0].textContent || '').replace(/\\s+/g, ' ').trim();
          const numMatch = (cells[1].textContent || '').replace(/,/g, '').trim().match(/\\d+/);
          if (!numMatch) continue;
          const val = parseInt(numMatch[0], 10) || 0;
          const star = cells[2] ? (cells[2].textContent || '').trim() : '';
          const isMine = star.indexOf('★') >= 0 || star.indexOf('*') >= 0;

          if (label.indexOf('总计') >= 0) {{
            total_real = val;
            hasTotal = true;
          }} else {{
            tiers.push({{ label, count: val, is_mine: isMine }});
            if (isMine) my_tier = label;
            if (label.indexOf('预置') >= 0) preset_count = val;
            else if (label.indexOf('培养方案') >= 0) plan_count = val;
            else if (label.indexOf('高年级') >= 0) senior_count = val;
            else if (label.indexOf('其他') >= 0) other_count = val;
          }}
        }}
        if (!hasTotal) {{
          total_real = tiers.reduce((a, b) => a + b.count, 0);
        }}

        return {{
          preset_count,
          plan_count,
          senior_count,
          other_count,
          total_real,
          my_tier,
          tiers,
          fetched_at: new Date().toISOString()
        }};
        """
        return self._run_async_job(body_js, timeout_sec=9.0, request_timeout_sec=7.0, read_only=True)

    def search_courses(
        self,
        keyword: str,
        max_courses: int = 8,
        *,
        schedule_filter: dict[str, int | bool] | None = None,
        search_offset: int = 1,
        exact_course: str = "",
        timeout_sec: float = 20.0,
        request_timeout_sec: float = 14.0,
        _strict_ids: bool = False,
    ) -> dict[str, Any]:
        """Search live courses and fetch matching teaching classes in the WebView."""
        body_js = f"""
        const val = (id) => ((document.getElementById(id) || {{}}).value || '');
        const xnm = val('xkxnm');
        const xqm = val('xkxqm');
        const xkkz_id = val('xkkz_id');
        if (!xnm || !xqm || !xkkz_id) {{
          throw new Error('请先在教务页登录并进入“本研一体化选课”页面');
        }}
        const gnmkdm = new URLSearchParams(location.search).get('gnmkdm') || val('gnmkdmKey') || 'N253512';
        const kw = {json.dumps(keyword.strip())};
        const maxCourses = {int(max_courses)};
        const exactCourse = {json.dumps(exact_course)};
        const scheduleFilter = {json.dumps(schedule_filter or None)};
        const startRow = {int(search_offset)};
        const pageSize = 40;

        const baseParams = {{
          rwlx: val('rwlx'), xklc: val('xklc'), xkly: val('xkly'), bklx_id: val('bklx_id'),
          sfkkjyxdxnxq: val('sfkkjyxdxnxq'), kzkcgs: val('kzkcgs'),
          xqh_id: val('xqh_id'), jg_id: val('jg_id_1'),
          njdm_id_1: val('njdm_id_1'), zyh_id_1: val('zyh_id_1'), gnjkxdnj: val('gnjkxdnj'),
          zyh_id: val('zyh_id'), zyfx_id: val('zyfx_id'), njdm_id: val('njdm_id'), bh_id: val('bh_id'),
          bjgkczxbbjwcx: val('bjgkczxbbjwcx'), xbm: val('xbm'), xslbdm: val('xslbdm'),
          mzm: val('mzm'), xz: val('xz'), ccdm: val('ccdm'), xsbj: val('xsbj'),
          sfkknj: val('sfkknj'), sfkkzy: val('sfkkzy'), kzybkxy: val('kzybkxy'),
          sfznkx: val('sfznkx'), zdkxms: val('zdkxms'), sfkxq: val('sfkxq'),
          bhbcyxkjxb: val('bhbcyxkjxb'), sfkcfx: val('sfkcfx'), kkbk: val('kkbk'),
          kkbkdj: val('kkbkdj'), bklbkcj: val('bklbkcj'), sfkgbcx: val('sfkgbcx'),
          sfrxtgkcxd: val('sfrxtgkcxd'), xkkz_xh: val('xkkz_xh'), tykczgxdcs: val('tykczgxdcs'),
          xkxnm: xnm, xkxqm: xqm, kklxdm: val('kklxdm'), bbhzxjxb: val('bbhzxjxb'),
          zxgbxkkg: val('zxgbxkkg'), adzxk: val('adzxk'), kxqxsbj: val('kxqxsbj'),
          xkkz_id: xkkz_id, rlkz: val('rlkz'), xkzgbj: val('xkzgbj'),
          txbsfrl: val('txbsfrl'), cdrlkz: val('cdrlkz'), rlzlkz: val('rlzlkz'),
          xkxskcgskg: val('xkxskcgskg'), cxcykclxxskg: val('cxcykclxxskg'),
          jxbzcxskg: val('jxbzcxskg')
        }};
        if (val('jxbzbkg') === '1') baseParams.jxbzb = val('jxbzb');
        if (val('jxbzhkg') === '1') baseParams.zh = val('zh');

        const partParams = new URLSearchParams(Object.assign({{}}, baseParams, {{
          kspage: String(startRow),
          jspage: String(startRow + pageSize - 1)
        }}));
        if (kw) {{
          partParams.set('filter_list[0]', kw);
        }}

        async function queryJson(endpoint, params, label) {{
          const res = await portalFetch('/jwglxt/xsxk/' + endpoint + '?gnmkdm=' + encodeURIComponent(gnmkdm), {{
            method: 'POST',
            credentials: 'same-origin',
            signal: requestSignal,
            headers: {{
              'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
              'X-Requested-With': 'XMLHttpRequest'
            }},
            body: params.toString()
          }});
          if (strictIds && res.redirected) throw Error('备链查询发生重定向');
          if (!res.ok) {{
            if (res.status === 429 || res.status === 401 || res.status === 403) {{
              stopReason = res.status === 429 ? '教务请求过于频繁，请稍后再试'
                : res.status === 403 ? '教务拒绝请求（HTTP 403），请检查教务页面'
                : '教务登录状态已失效，请返回教务页确认';
              if (res.status === 401) throw Object.assign(new Error(stopReason), {{authExpired: true}});
              throw new Error(stopReason);
            }}
            throw new Error(label + '失败（HTTP ' + res.status + '）');
          }}
          try {{
            return await res.json();
          }} catch (error) {{
            if (requestSignal.aborted) throw error;
            if (res.redirected && /login|newsso|cas|auth/i.test(res.url || '')) {{
              stopReason = '教务登录状态已失效，请返回教务页确认';
              throw Object.assign(new Error(stopReason), {{authExpired: true}});
            }}
            throw new Error(stopReason || label + '返回了无法识别的数据，请检查教务登录状态', {{ cause: error }});
          }}
        }}

        let stopReason = '';
        const partJson = await queryJson('zzxkyzb_cxZzxkYzbPartDisplay.html', partParams, '课程列表查询');
        if (!partJson || partJson.flag === false || String(partJson.flag) === '0') {{
          throw new Error((partJson && partJson.msg) || '课程查询被拒绝，请确认登录态正常');
        }}
        if (!Array.isArray(partJson.tmpList)) {{
          throw new Error('教务课程列表格式异常，请返回教务页确认登录状态');
        }}
        const tmpList = partJson.tmpList;

        // Group metadata by kch_id
        const metaByJxb = new Map();
        const courseMap = new Map();
        for (let i = 0; i < tmpList.length; i++) {{
          const m = tmpList[i];
          const courseId = String(m?.kch_id ?? '').trim();
          if (!courseId) continue;
          if (exactCourse && courseId !== exactCourse) continue;
          const classId = String(m.jxb_id ?? '').trim();
          if (classId) metaByJxb.set(classId, m);
          if (!courseMap.has(courseId)) {{
            courseMap.set(courseId, {{ row: startRow + i, course: {{
              kch_id: courseId,
              kcmc: m.kcmc || '',
              credits: parseFloat(m.xf || m.jxbxf || '0') || 0,
              cxbj: m.cxbj || '0',
              fxbj: m.fxbj || '0',
              xxkbj: m.xxkbj || '0',
              dzm: m.dzm || '',
              kklxdm: m.kklxdm || val('kklxdm')
            }} }});
          }}
        }}
        let exactFallback = false;
        if (exactCourse && !courseMap.has(exactCourse)) {{
          exactFallback = true;
          courseMap.set(exactCourse, {{
            row: startRow,
            course: {{
              kch_id: exactCourse,
              kcmc: '',
              credits: 0,
              cxbj: '0',
              fxbj: '0',
              xxkbj: '0',
              dzm: '',
              kklxdm: val('kklxdm')
            }}
          }});
        }}

        const cleanHtml = (s) => String(s || '')
          .replace(/<br\\s*\\/?>/gi, '\\n').replace(/<[^>]+>/g, '')
          .replace(/&(?:nbsp|#160|#x0*a0);/gi, ' ').trim();
        const posInt = (...vals) => {{
          for (const v of vals) {{
            const n = parseInt(String(v ?? '').trim(), 10);
            if (Number.isFinite(n) && n > 0) return n;
          }}
          return 0;
        }};
        const nonNegInt = (...vals) => {{
          for (const v of vals) {{
            const m = String(v ?? '').trim().match(/^\\d+/);
            if (m) return parseInt(m[0], 10);
          }}
          return 0;
        }};
        const schedulePattern = new RegExp({json.dumps(SCHEDULE_SEGMENT_PATTERN)}, 'g');
        const weekdays = {json.dumps(WEEKDAY_MAP)};
        const clampPeriod = (period) => Math.max(1, Math.min(13, period));
        const matchesSchedule = (schedule) => {{
          if (!scheduleFilter) return true;
          const {{ day, start_period, end_period, period_count, exclude_early_morning }} = scheduleFilter;
          const hasTimeTarget = Boolean(day || start_period || end_period || period_count);
          let matchedTarget = !hasTimeTarget;
          for (const match of schedule.matchAll(schedulePattern)) {{
            const a = Number(match[2]);
            const b = Number(match[3] || match[2]);
            const slotStart = clampPeriod(Math.min(a, b));
            const slotEnd = clampPeriod(Math.max(a, b));
            if (exclude_early_morning && slotStart <= 2) return false;
            if (matchedTarget) continue;
            if (day && weekdays[match[1]] !== day) continue;
            if (period_count && slotEnd - slotStart + 1 !== period_count) continue;
            if (!start_period || (slotStart <= end_period && slotEnd >= start_period)) {{
              matchedTarget = true;
            }}
          }}
          return matchedTarget;
        }};

        async function loadClasses(cm) {{
          const jxbParams = new URLSearchParams(Object.assign({{}}, baseParams, {{
            kch_id: cm.kch_id,
            cxbj: cm.cxbj,
            fxbj: cm.fxbj,
            dzm: encodeURIComponent(cm.dzm || '')
          }}));
          if (kw) jxbParams.set('filter_list[0]', kw);

          const jxbList = await queryJson('zzxkyzbjk_cxJxbWithKchZzxkYzb.html', jxbParams, '教学班查询');
          if (!Array.isArray(jxbList)) throw new Error(jxbList?.msg || '教务教学班数据格式异常');
          const classes = [];
          for (let j = 0; j < jxbList.length; j++) {{
            const d = jxbList[j];
            const classId = String(d?.jxb_id ?? '').trim();
            if (strictIds && (!classId || (d.kch_id && String(d.kch_id) !== cm.kch_id))) {{
              throw Error('备链教学班信息异常');
            }}
            if (!classId) continue;
            const m = metaByJxb.get(classId) || {{}};
            const schedule = cleanHtml(d.sksj) || cleanHtml(m.sksj);
            if (!matchesSchedule(schedule)) continue;
            const capacity = posInt(d.jxbrl, m.jxbrl, d.zrl, m.zrl, d.rl, m.rl, d.jxbzrl, m.jxbzrl);
            const ref_enrolled = nonNegInt(d.yxzrs, d.jxbrs, m.yxzrs, m.jxbrs);
            if (scheduleFilter && scheduleFilter.hide_full && capacity > 0 && ref_enrolled >= capacity) continue;
            // Parse jsxx like "10012632/朱亭锦/讲师"
            let teacher_id = '', teacher = '', teacher_title = '';
            if (d.jsxx) {{
              const firstT = String(d.jsxx).split(';')[0];
              const parts = firstT.split('/');
              teacher_id = (parts[0] || '').trim();
              teacher = (parts[1] || parts[0] || '').trim();
              teacher_title = (parts[2] || '').trim();
            }}
            const courseName = cm.kcmc || d.kcmc || m.kcmc || '';
            classes.push({{
              jxb_id: classId,
              do_jxb_id: d.do_jxb_id || (strictIds ? '' : d.jxb_id || m.jxb_id || ''),
              kch_id: cm.kch_id,
              kcmc: courseName,
              jxbmc: m.jxbmc || d.jxbmc || (courseName ? courseName + '-' + (j + 1) : classId),
              credits: parseFloat(d.xf || d.jxbxf || cm.credits || m.xf || '0') || 0,
              teacher,
              teacher_title,
              teacher_id,
              schedule_text: schedule,
              location: cleanHtml(d.jxdd) || cleanHtml(m.jxdd),
              campus: d.xqumc || m.xqumc || '',
              college: d.kkxymc || m.kkxymc || '',
              remark: cleanHtml(d.xkbz) || cleanHtml(m.xkbz),
              teaching_mode: d.jxms || m.jxms || '',
              capacity,
              ref_enrolled,
              kklxdm: d.kklxdm || m.kklxdm || cm.kklxdm || val('kklxdm'),
              xkkz_id: xkkz_id,
              cxbj: d.cxbj || cm.cxbj || '0',
              xxkbj: d.xxkbj || cm.xxkbj || '0',
              source: 'live_search'
            }});
          }}
          return {{ course: cm, classes }};
        }}

        const courses = [];
        const allClasses = [];
        const failures = [];
        const courseEntries = Array.from(courseMap.values());
        const limit = Math.min(courseEntries.length, scheduleFilter ? 16 : maxCourses);
        let ci = 0;
        let nextStart = 0;

        // Read-only requests can overlap without starting them in a burst.
        while (ci < limit && courses.length < maxCourses && !stopReason && !requestSignal.aborted && !primaryFailure && !protectedResponse) {{
          const count = Math.min(3, limit - ci, maxCourses - courses.length);
          const pending = [];
          for (let j = 0; j < count; j++) {{
            const wait = nextStart - performance.now();
            if (wait > 0) await new Promise(resolve => setTimeout(resolve, Math.ceil(wait)));
            if (stopReason || requestSignal.aborted || primaryFailure || protectedResponse) break;
            nextStart = performance.now() + 200;
            const {{ course }} = courseEntries[ci++];
            pending.push(loadClasses(course).catch(error => ({{
              error: requestSignal.aborted ? '教务查询超时' : error.message
            }})));
          }}
          for (const result of await Promise.all(pending)) {{
            if (result.error) {{
              failures.push(result.error);
            }} else if (!scheduleFilter || result.classes.length) {{
              courses.push(result.course);
              allClasses.push(...result.classes);
            }}
          }}
        }}

        if (exactFallback && !allClasses.length && !stopReason && !requestSignal.aborted) {{
          return {{ courses: [], classes: [], next_offset: null, warning: '' }};
        }}

        const interrupted = stopReason || (requestSignal.aborted ? '教务查询超时，请稍后重试' : '');
        const warning = interrupted || (failures.length
          ? '有 ' + failures.length + ' 门课程的教学班查询失败：' + failures[0]
          : '');
        if (warning && !courses.length && (interrupted || failures.length === ci)) {{
          throw new Error(warning);
        }}
        let nextOffset = null;
        if (!exactCourse && !interrupted) {{
          if (ci < courseEntries.length) nextOffset = courseEntries[ci].row;
          else if (tmpList.length >= pageSize) nextOffset = startRow + pageSize;
        }}
        return {{ courses, classes: allClasses, next_offset: nextOffset, warning }};
        """
        return self._run_async_job(
            body_js,
            timeout_sec=max(1.5, float(timeout_sec)),
            request_timeout_sec=max(1.0, float(request_timeout_sec)),
            _strict_ids=_strict_ids, read_only=True,
        )

    def fetch_selected_courses(
        self,
        *,
        timeout_sec: float = 20.0,
        request_timeout_sec: float = 14.0,
        _strict_ids: bool = False,
    ) -> list[dict[str, Any]]:
        """Fetch live currently selected courses directly from SHU ChoosedDisplay API."""
        body_js = self._selected_body()
        res = self._run_async_job(
            body_js,
            timeout_sec=max(1.5, float(timeout_sec)),
            request_timeout_sec=max(1.0, float(request_timeout_sec)),
            _strict_ids=_strict_ids, read_only=True, selected_query=True,
        )
        if _strict_ids and not isinstance(res.get("selected"), list):
            raise RuntimeError("无法确认备链已选课表")
        return list(res.get("selected") or [])

    @staticmethod
    def _selected_body(*, probe: bool = False) -> str:
        return "const sessionProbe = " + json.dumps(probe) + ";" + r"""
        const startedAt = Date.now();
        const val = (id) => ((document.getElementById(id) || {}).value || '');
        const xnm = val('xkxnm');
        const xqm = val('xkxqm');
        if (!xnm || !xqm) throw new Error('请先在教务页进入“本研一体化选课”页面');
        const gnmkdm = new URLSearchParams(location.search).get('gnmkdm') || val('gnmkdmKey') || 'N253512';

        const params = new URLSearchParams({
          jg_id: val('jg_id_1'),
          zyh_id: val('zyh_id'),
          njdm_id: val('njdm_id'),
          zyfx_id: val('zyfx_id'),
          bh_id: val('bh_id'),
          xz: val('xz'),
          ccdm: val('ccdm'),
          xqh_id: val('xqh_id'),
          xkxnm: xnm,
          xkxqm: xqm,
          xkly: val('xkly')
        });

        const resp = await portalFetch('/jwglxt/xsxk/zzxkyzb_cxZzxkYzbChoosedDisplay.html?gnmkdm=' + encodeURIComponent(gnmkdm), {
          method: 'POST',
          credentials: 'same-origin',
          cache: 'no-store',
          signal: requestSignal,
          headers: {
            'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
            'X-Requested-With': 'XMLHttpRequest'
          },
          body: params.toString()
        });
        if (resp.status === 401) throw Object.assign(new Error('教务登录已失效'), {authExpired: true});
        if (!resp.ok) throw new Error('已选课表查询失败 HTTP ' + resp.status);
        const rawText = (await resp.text()).trim();
        if (rawText.startsWith('<')) observeResponse(resp, rawText);
        if (strictIds && resp.redirected) throw Error('备链查询发生重定向');
        if ((resp.redirected && /login|newsso|cas|auth/i.test(resp.url || ''))
            || /统一身份认证|id=["']loginForm["']|newsso\.shu\.edu\.cn/i.test(rawText)) {
          throw Object.assign(new Error('教务登录状态已失效，请返回教务页确认'), {authExpired: true});
        }
        if (sessionProbe && resp.redirected) throw Error('已选课表查询被重定向，请检查教务页面');
        let data;
        try {
          data = JSON.parse(rawText);
        } catch (err) {
          throw new Error('已选课表返回非 JSON 数据（教务可能高并发拥堵或登录失效）');
        }
        if (!Array.isArray(data)) {
          if (sessionProbe) throw Error('已选课表格式异常，无法确认会话');
          const detail = data && typeof data === 'object' ? (data.msg || data.message || data.error || '') : '';
          throw new Error(detail ? ('已选课表接口返回异常：' + detail) : '已选课表返回格式异常（非数组），拒绝按空课表处理');
        }

        if (sessionProbe) {
          const end = Date.now();
          const date = resp.headers?.get?.('Date') || '';
          const server = Date.parse(date);
          return {
            ok: true, status: resp.status, rtt_ms: Math.max(0, end - startedAt),
            server_date: date, hidden: Boolean(document.hidden),
            offset_ms: Number.isFinite(server) ? server - Math.round((startedAt + end) / 2) : null
          };
        }

        const cleanHtml = (s) => String(s || '').replace(/<br\s*\/?>/gi, '\n').replace(/<[^>]+>/g, '').trim();
        const posInt = (...vals) => {
          for (const v of vals) {
            const n = parseInt(String(v ?? '').trim(), 10);
            if (Number.isFinite(n) && n > 0) return n;
          }
          return 0;
        };
        const nonNegInt = (...vals) => {
          for (const v of vals) {
            const m = String(v ?? '').trim().match(/^\d+/);
            if (m) return parseInt(m[0], 10);
          }
          return 0;
        };
        const selected = data.map((m) => {
          let teacher_id = '', teacher = '', teacher_title = '';
          if (m.jsxx) {
            const parts = String(m.jsxx).split(';')[0].split('/');
            teacher_id = (parts[0] || '').trim();
            teacher = (parts[1] || parts[0] || '').trim();
            teacher_title = (parts[2] || '').trim();
          }
          const jxb_id = m.jxb_id || m.t_jxb_id || '';
          const domRow = (jxb_id && document.getElementById) ? document.getElementById('tr_' + jxb_id) : null;
          const domRsText = (domRow && domRow.querySelector) ? ((domRow.querySelector('.rsxx') || {}).textContent || '') : '';
          const domRatio = domRsText.match(/(\d+)\s*\/\s*(\d+)/);
          const domCap = (domRow && domRow.querySelector) ? ((domRow.querySelector('.jxbrl') || {}).textContent || '') : '';
          const domRef = (domRow && domRow.querySelector) ? ((domRow.querySelector('.jxbrs') || {}).textContent || '') : '';
          return {
            jxb_id,
            do_jxb_id: m.do_jxb_id || (strictIds ? '' : jxb_id),
            kch_id: m.t_kch_id || m.kch_id || '',
            kcmc: m.kcmc || '',
            jxbmc: m.jxbmc || m.kcmc || '',
            credits: parseFloat(m.xf || m.jxbxf || '0') || 0,
            teacher,
            teacher_title,
            teacher_id,
            schedule_text: cleanHtml(m.sksj),
            location: cleanHtml(m.jxdd),
            campus: m.xqumc || m.xqmc || '',
            college: m.kkxymc || '',
            remark: cleanHtml(m.xkbz),
            teaching_mode: m.jxms || '',
            capacity: posInt(m.jxbrl, m.zrl, m.rl, m.jxbzrl, domCap, domRatio && domRatio[2]),
            ref_enrolled: nonNegInt(m.yxzrs, m.jxbrs, domRef, domRatio && domRatio[1]),
            sxbj: String(m.sxbj || ''),
            is_preset: String(m.zixf || '') === '0' || String(m.sxbj || '') === '1',
            status_label: String(m.zixf || '') === '0' ? '系统调整/预置' : (String(m.sxbj || '') === '1' ? '已选上' : '待筛选'),
            isktk: String(m.isktk || '1'),
            cxbj: String(m.cxbj || '0'),
            xxkbj: String(m.xxkbj || '0'),
            kklxdm: String(m.kklxdm || ''),
            xkkz_id: String(m.xkkz_id || val('xkkz_id')),
            jxbzls: parseInt(m.jxbzls || '1', 10) || 1
          };
        });
        return { selected };
        """

    def fetch_course_classes_by_code(
        self,
        kch_id: str,
        *,
        timeout_sec: float = 20.0,
        request_timeout_sec: float = 14.0,
    ) -> dict[str, dict[str, Any]]:
        """Query all teaching classes for an exact course code, keyed by jxb_id."""
        if not kch_id:
            return {}
        res = self.search_courses(
            kch_id,
            max_courses=1,
            exact_course=kch_id,
            timeout_sec=timeout_sec,
            request_timeout_sec=request_timeout_sec,
        )
        return {
            str(cls["jxb_id"]): cls
            for cls in (res.get("classes") or [])
            if isinstance(cls, dict) and cls.get("jxb_id")
        }

    def resolve_fresh_do_jxb_id(self, kch_id: str, jxb_id: str) -> dict[str, Any]:
        """Refresh the enrollment identifier by expanding only the exact course code."""
        if not kch_id or not jxb_id:
            return {}
        return self.fetch_course_classes_by_code(kch_id).get(jxb_id, {})

    def drop_course(self, kch_id: str, do_jxb_id: str) -> dict[str, Any]:
        """Drop one enrolled teaching class via SHU's tuikBcZzxkYzb endpoint."""
        body_js = f"""
        const val = (id) => ((document.getElementById(id) || {{}}).value || '');
        const xnm = val('xkxnm');
        const xqm = val('xkxqm');
        const gnmkdm = new URLSearchParams(location.search).get('gnmkdm') || val('gnmkdmKey') || 'N253512';
        if (!xnm || !xqm) throw new Error('请先在教务页进入“本研一体化选课”页面');

        const params = new URLSearchParams({{
          kch_id: {json.dumps(kch_id)},
          jxb_ids: {json.dumps(do_jxb_id)},
          xkxnm: xnm,
          xkxqm: xqm,
          txbsfrl: val('txbsfrl') || '0'
        }});

        const resp = await portalFetch('/jwglxt/xsxk/zzxkyzb_tuikBcZzxkYzb.html?gnmkdm=' + encodeURIComponent(gnmkdm), {{
          method: 'POST',
          credentials: 'same-origin',
          headers: {{
            'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
            'X-Requested-With': 'XMLHttpRequest'
          }},
          body: params.toString()
        }});
        if (!resp.ok) return {{ ok: false, transient: resp.status >= 500, code: String(resp.status), msg: 'HTTP ' + resp.status }};
        const rawText = (await resp.text()).trim();
        let data = rawText;
        try {{ data = JSON.parse(rawText); }} catch (e) {{}}
        const code = String(data);
        if (code === '1') return {{ ok: true, transient: false, code: '1', msg: '退课成功' }};
        if (code === '2') return {{ ok: false, transient: true, code: '2', msg: '服务器繁忙' }};
        if (code === '3') return {{ ok: false, transient: true, code: '3', msg: '服务器未知异常' }};
        if (code === '4') return {{ ok: false, transient: false, code: '4', msg: '非法访问校验未通过' }};
        if (code === '5') return {{ ok: false, transient: false, code: '5', msg: '页面校验超时，请刷新教务页后重试' }};
        return {{ ok: false, transient: false, code: code, msg: code || '退课返回未知响应' }};
        """
        return self._run_async_job(body_js, timeout_sec=20.0)

    def enroll_course(
        self,
        *,
        kch_id: str,
        do_jxb_id: str,
        kcmc: str,
        kklxdm: str = "",
        xkkz_id: str = "",
        cxbj: str = "0",
        xxkbj: str = "0",
    ) -> dict[str, Any]:
        """Enroll in one teaching class via SHU's xkBcZyZzxkYzb endpoint."""
        body_js = f"""
        const val = (id) => ((document.getElementById(id) || {{}}).value || '');
        const xnm = val('xkxnm');
        const xqm = val('xkxqm');
        const gnmkdm = new URLSearchParams(location.search).get('gnmkdm') || val('gnmkdmKey') || 'N253512';
        if (!xnm || !xqm) throw new Error('请先在教务页进入“本研一体化选课”页面');

        const rlkz = val('rlkz');
        const cdrlkz = val('cdrlkz');
        const rlzlkz = val('rlzlkz');
        const sxbj = (rlkz === '1' || cdrlkz === '1' || rlzlkz === '1') ? '1' : '0';

        const params = new URLSearchParams({{
          jxb_ids: {json.dumps(do_jxb_id)},
          kch_id: {json.dumps(kch_id)},
          kcmc: {json.dumps(kcmc)},
          rwlx: val('rwlx'),
          rlkz: rlkz,
          cdrlkz: cdrlkz,
          rlzlkz: rlzlkz,
          sxbj: sxbj,
          xxkbj: {json.dumps(xxkbj or "0")},
          qz: '0',
          cxbj: {json.dumps(cxbj or "0")},
          xkkz_id: {json.dumps(xkkz_id)} || val('xkkz_id'),
          njdm_id: val('njdm_id'),
          zyh_id: val('zyh_id'),
          kklxdm: {json.dumps(kklxdm)} || val('kklxdm'),
          xklc: val('xklc'),
          xkxnm: xnm,
          xkxqm: xqm,
          jcxx_id: ''
        }});

        const resp = await portalFetch('/jwglxt/xsxk/zzxkyzbjk_xkBcZyZzxkYzb.html?gnmkdm=' + encodeURIComponent(gnmkdm), {{
          method: 'POST',
          credentials: 'same-origin',
          headers: {{
            'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
            'X-Requested-With': 'XMLHttpRequest'
          }},
          body: params.toString()
        }});
        if (!resp.ok) return {{ ok: false, transient: resp.status >= 500, flag: String(resp.status), msg: 'HTTP ' + resp.status }};
        const data = await resp.json();
        const flag = String((data && data.flag) != null ? data.flag : '');
        const msg = String((data && data.msg) || '');
        if (flag === '1' || flag === '6' || flag === '3') {{
          return {{ ok: true, transient: false, flag, msg: msg || '选课成功' }};
        }}
        if (flag === '-1') {{
          return {{ ok: false, transient: false, flag, msg: '该教学班已无余量（' + msg + '）' }};
        }}
        if (flag === '2') {{
          return {{ ok: false, transient: false, flag, msg: '上课时间冲突：' + msg }};
        }}
        const transient = msg.indexOf('繁忙') >= 0 || msg.indexOf('超时') >= 0;
        return {{ ok: false, transient, flag, msg: msg || ('选课未成功 (flag=' + flag + ')') }};
        """
        return self._run_async_job(body_js, timeout_sec=20.0)

    def probe_portal_clock(self) -> dict[str, Any]:
        """Validate the session with one authenticated read, without returning the roster."""
        try:
            return self._run_async_job(
                self._selected_body(probe=True), timeout_sec=6.0, request_timeout_sec=4.5,
                read_only=True, clock_probe=True,
            )
        except PortalAuthError as exc:
            return {"ok": False, "auth_expired": True, "error": str(exc)}
        except PortalSwitchError:
            raise
        except (RuntimeError, TimeoutError) as exc:
            return {"ok": False, "error": str(exc)}

    def execute_round2_grab_wave(
        self,
        *,
        drops: list[dict[str, Any]],
        enrolls: list[dict[str, Any]],
        request_timeout_ms: int = 5000,
        stagger_ms: int = 140,
        max_concurrency: int = 2,
        wave_budget_ms: int = 0,
        straggler_grace_ms: int = 800,
        expected_generation: int | None = None,
    ) -> dict[str, Any]:
        """
        Execute one high-performance, low-risk Round 2 grab wave inside the WebView.
        - Runs ready drops and unblocked enrolls with bounded concurrency & jittered stagger.
        - Prioritizes newly unblocked chained enrolls ahead of queued tail operations with a
          brief jittered handoff to avoid exact same-millisecond session collisions.
        - Immediately halts remaining un-dispatched queued ops within the wave upon risk block,
          auth expiry, rate limit (429/403/频繁), or not-open-yet responses.
        - Respects remaining wave time budget (`wave_budget_ms`) and flushes fast completed
          results early when a single straggler hangs beyond `straggler_grace_ms`.
        - Parses `Retry-After` on 429/503 and classifies 403/404, 5xx, timeouts, CAPTCHA/WAF
          blocks, HTML busy pages, not-open-yet, validation errors, and full classes safely.
        """
        timeout_ms = max(500, min(15000, int(request_timeout_ms or 5000)))
        budget_ms = max(0, int(wave_budget_ms or 0))
        if budget_ms > 0:
            timeout_ms = min(timeout_ms, max(500, budget_ms))
        stagger = max(0, min(1000, int(stagger_ms or 0)))
        concurrency = max(1, min(4, int(max_concurrency or 2)))
        grace_ms = max(0, min(5000, int(straggler_grace_ms or 0)))
        if budget_ms > 0:
            outer_timeout_sec = max(2.0, (budget_ms / 1000.0) + 1.5)
        else:
            outer_timeout_sec = max(4.0, (timeout_ms / 1000.0) * 2.5 + 2.5)

        body_js = f"""
        const val = (id) => ((document.getElementById(id) || {{}}).value || '');
        const xnm = val('xkxnm');
        const xqm = val('xkxqm');
        const gnmkdm = new URLSearchParams(location.search).get('gnmkdm') || val('gnmkdmKey') || 'N253512';
        if (!xnm || !xqm) throw new Error('请先在教务页进入“本研一体化选课”页面');

        const dropsInput = {json.dumps(drops, ensure_ascii=False)};
        const enrollsInput = {json.dumps(enrolls, ensure_ascii=False)};
        const reqTimeoutMs = {timeout_ms};
        const waveBudgetMs = {budget_ms};
        const staggerMs = {stagger};
        const maxConc = {concurrency};
        const stragglerGraceMs = {grace_ms};
        const waveStart = performance.now();
        const waveDeadline = waveBudgetMs > 0 ? (waveStart + waveBudgetMs) : Infinity;
        let latestServerDate = '';

        const rlkz = val('rlkz');
        const cdrlkz = val('cdrlkz');
        const rlzlkz = val('rlzlkz');
        const sxbj = (rlkz === '1' || cdrlkz === '1' || rlzlkz === '1') ? '1' : '0';
        const domXkkz = val('xkkz_id');
        const domKklxdm = val('kklxdm');
        const domNjdm = val('njdm_id');
        const domZyh = val('zyh_id');
        const domRwlx = val('rwlx');
        const domXklc = val('xklc');
        const domTxbsfrl = val('txbsfrl') || '0';

        function isLoginResponse(resp, text) {{
          if (resp && resp.redirected && /login|newsso|cas|auth/i.test(resp.url || '')) return true;
          return /统一身份认证|id=["']loginForm["']|newsso\\.shu\\.edu\\.cn/i.test(text || '');
        }}

        function isRiskBlockText(text) {{
          return /验证码|人机验证|滑动验证|图形验证|行为验证|安全验证|您已被禁止选课|禁止该用户选课|暂停.{{0,4}}选课资格|账号.{{0,6}}(?:封|禁|锁)|封禁|黑名单|安全拦截|拦截访问|请求已被拦截|您的IP已被|访问被拒绝|access denied|web application firewall|\\bWAF\\b/i.test(text || '');
        }}

        function isRateLimitText(text) {{
          return /过于频繁|操作频繁|请求频繁|访问频繁|频率过高|请勿频繁|点击过快|提交过快|触发限流|限流|too many requests|rate\\s*limit/i.test(text || '');
        }}

        function parseRetryAfterMs(resp) {{
          const raw = resp && resp.headers && resp.headers.get ? String(resp.headers.get('Retry-After') || '').trim() : '';
          if (!raw) return 0;
          if (/^\\d+(?:\\.\\d+)?$/.test(raw)) {{
            return Math.max(0, Math.min(60000, Math.round(parseFloat(raw) * 1000)));
          }}
          const parsed = Date.parse(raw);
          if (Number.isFinite(parsed)) {{
            return Math.max(0, Math.min(60000, parsed - Date.now()));
          }}
          return 0;
        }}

        function classifyHttpFailure(status, resp, text, elapsedMs) {{
          const retryAfterMs = parseRetryAfterMs(resp);
          if (status === 404) {{
            return {{
              ok: false, retryable: true, congestion: true, is_404: true, status: 404,
              code: '404', msg: '教务返回 404（系统可能尚未开放或高并发节点异常）', elapsed_ms: elapsedMs
            }};
          }}
          if (status === 429) {{
            return {{
              ok: false, retryable: true, congestion: true, rate_limited: true, status: 429,
              retry_after_ms: retryAfterMs,
              code: '429',
              msg: retryAfterMs > 0
                ? ('教务限流（HTTP 429，Retry-After ' + (retryAfterMs / 1000).toFixed(1) + 's）')
                : '教务限流（HTTP 429），正在自动退避重试',
              elapsed_ms: elapsedMs
            }};
          }}
          if (status === 401 || status === 403) {{
            const authExpired = status === 401 || isLoginResponse(resp, text);
            if (authExpired) {{
              return {{
                ok: false, retryable: true, congestion: false, auth_expired: true, status,
                code: String(status),
                msg: '教务登录态疑似失效（HTTP ' + status + '）',
                elapsed_ms: elapsedMs
              }};
            }}
            if (isRiskBlockText(text)) {{
              return {{
                ok: false, retryable: false, congestion: false, risk_blocked: true, status,
                code: 'RISK_' + status,
                msg: '检测到教务安全拦截/验证码（HTTP ' + status + '），已自动熔断保护',
                elapsed_ms: elapsedMs
              }};
            }}
            return {{
              ok: false, retryable: true, congestion: true, rate_limited: true, status,
              retry_after_ms: retryAfterMs,
              code: String(status),
              msg: '教务网关限流/拒绝（HTTP ' + status + '），已降速退避',
              elapsed_ms: elapsedMs
            }};
          }}
          if (status === 408 || status >= 500) {{
            return {{
              ok: false, retryable: true, congestion: true, status,
              retry_after_ms: retryAfterMs,
              code: String(status), msg: '教务高并发拥堵（HTTP ' + status + '）', elapsed_ms: elapsedMs
            }};
          }}
          return {{
            ok: false, retryable: true, congestion: true, status,
            code: String(status), msg: 'HTTP ' + status, elapsed_ms: elapsedMs
          }};
        }}

        const inFlightControllers = new Set();
        let stragglerTimer;
        let hasDefinitiveResult = false;
        let pendingChainWaiters = 0;
        let waveHaltReason = '';

        function maybeArmStragglerCutoff() {{
          if (!stragglerGraceMs || !hasDefinitiveResult || stragglerTimer !== undefined) return;
          if (queue.length > 0 || pendingChainWaiters > 0 || inFlightControllers.size === 0) return;
          stragglerTimer = setTimeout(() => {{
            stragglerTimer = undefined;
            if (queue.length === 0 && pendingChainWaiters === 0 && inFlightControllers.size > 0) {{
              for (const entry of inFlightControllers) {{
                entry.stragglerCut = true;
                try {{ entry.controller.abort(); }} catch (_e) {{}}
              }}
            }}
          }}, stragglerGraceMs);
        }}

        function clearStragglerTimer() {{
          if (stragglerTimer !== undefined) {{
            clearTimeout(stragglerTimer);
            stragglerTimer = undefined;
          }}
        }}

        function recordSettledOutcome(out) {{
          if (out && !out.skipped_wave_halt && !out.skipped_waiting_drop) {{
            if (primaryFailure) waveHaltReason = waveHaltReason || 'primaryFailure';
            if (out.risk_blocked) waveHaltReason = waveHaltReason || 'risk_blocked';
            else if (out.auth_expired) waveHaltReason = waveHaltReason || 'auth_expired';
            else if (out.rate_limited) waveHaltReason = waveHaltReason || 'rate_limited';
            else if (out.not_open_yet) waveHaltReason = waveHaltReason || 'not_open_yet';
          }}
          if (out && (out.ok || out.full || out.permanent || out.risk_blocked)) {{
            hasDefinitiveResult = true;
          }}
          maybeArmStragglerCutoff();
        }}

        async function fetchWithTimeout(url, bodyStr) {{
          const remainingWave = Number.isFinite(waveDeadline) ? Math.floor(waveDeadline - performance.now()) : reqTimeoutMs;
          if (remainingWave < 150) {{
            return {{ error: new Error('wave budget exhausted'), timedOut: true, budgetExceeded: true, elapsedMs: 0 }};
          }}
          const effectiveTimeout = Math.max(150, Math.min(reqTimeoutMs, remainingWave));
          let timer;
          let signal;
          const controller = typeof AbortController === 'function' ? new AbortController() : null;
          const entry = controller ? {{ controller, stragglerCut: false }} : null;
          if (controller) {{
            inFlightControllers.add(entry);
            timer = setTimeout(() => controller.abort(), effectiveTimeout);
            signal = controller.signal;
          }} else if (typeof AbortSignal !== 'undefined' && typeof AbortSignal.timeout === 'function') {{
            signal = AbortSignal.timeout(effectiveTimeout);
          }}
          const t0 = performance.now();
          try {{
            const resp = await fetch(url, {{
              method: 'POST',
              credentials: 'same-origin',
              cache: 'no-store',
              signal,
              headers: {{
                'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
                'X-Requested-With': 'XMLHttpRequest'
              }},
              body: bodyStr
            }});
            const dateHdr = resp.headers && resp.headers.get ? (resp.headers.get('Date') || '') : '';
            if (dateHdr) latestServerDate = dateHdr;
            const rawText = (await resp.text()).trim();
            observeResponse(resp, rawText);
            return {{ resp, rawText, elapsedMs: Math.round(performance.now() - t0) }};
          }} catch (err) {{
            const elapsedMs = Math.round(performance.now() - t0);
            const stragglerCut = Boolean(entry && entry.stragglerCut);
            const timedOut = Boolean(stragglerCut || (controller && controller.signal.aborted) || err?.name === 'AbortError' || err?.name === 'TimeoutError');
            if (onPrimary && !stragglerCut && (timedOut || ['TypeError', 'NetworkError'].includes(err?.name))) {{
              primaryFailure = true;
            }}
            return {{ error: err, timedOut, stragglerCut, elapsedMs }};
          }} finally {{
            if (timer !== undefined) clearTimeout(timer);
            if (entry) inFlightControllers.delete(entry);
          }}
        }}

        // Bounded-concurrency priority scheduler: newly unblocked chained enrolls jump ahead of normal queue.
        let activeCount = 0;
        let nextDispatchAt = 0;
        const queue = [];

        function drainQueue() {{
          while (activeCount < maxConc && queue.length > 0) {{
            const job = queue.shift();
            activeCount++;
            (async () => {{
              try {{
                if (staggerMs > 0 && !waveHaltReason) {{
                  const now = performance.now();
                  let wait = 0;
                  if (job.priority >= 10) {{
                    // Chained enroll right after blocking drop: short human-jittered handoff
                    // (50-100ms, bounded by staggerMs) to avoid exact same-ms session lock collision.
                    wait = Math.round(Math.min(staggerMs * 0.7, 50 + Math.random() * 50));
                  }} else {{
                    const jitterStep = staggerMs * (0.75 + Math.random() * 0.5);
                    wait = nextDispatchAt - now;
                    nextDispatchAt = Math.max(now, nextDispatchAt) + jitterStep;
                  }}
                  const maxWait = Number.isFinite(waveDeadline) ? Math.max(0, waveDeadline - now - 150) : wait;
                  const actualWait = Math.min(wait, maxWait);
                  if (actualWait > 0) await new Promise((r) => setTimeout(r, Math.ceil(actualWait)));
                }}
                const out = await job.fn();
                recordSettledOutcome(out);
                job.resolve(out);
              }} catch (e) {{
                job.reject(e);
              }} finally {{
                activeCount--;
                drainQueue();
                maybeArmStragglerCutoff();
              }}
            }})();
          }}
        }}

        function enqueueJob(fn, priority = 0) {{
          return new Promise((resolve, reject) => {{
            const job = {{ fn, resolve, reject, priority }};
            if (priority > 0) {{
              let insertIdx = 0;
              while (insertIdx < queue.length && queue[insertIdx].priority >= priority) insertIdx++;
              queue.splice(insertIdx, 0, job);
            }} else {{
              queue.push(job);
            }}
          }});
        }}

        function schedule(fn, priority = 0) {{
          const p = enqueueJob(fn, priority);
          drainQueue();
          return p;
        }}

        async function runDrop(d) {{
          if (waveHaltReason) {{
            return {{
              jxb_id: d.jxb_id, kch_id: d.kch_id, ok: false, retryable: true, skipped_wave_halt: true,
              code: 'WAVE_HALT', msg: '本轮触发保护/未开放，暂停剩余请求', elapsed_ms: 0
            }};
          }}
          const params = new URLSearchParams({{
            kch_id: d.kch_id || '',
            jxb_ids: d.do_jxb_id || d.jxb_id || '',
            xkxnm: xnm,
            xkxqm: xqm,
            txbsfrl: domTxbsfrl
          }});
          const res = await fetchWithTimeout(
            '/jwglxt/xsxk/zzxkyzb_tuikBcZzxkYzb.html?gnmkdm=' + encodeURIComponent(gnmkdm),
            params.toString()
          );
          if (res.error) {{
            return {{
              jxb_id: d.jxb_id, kch_id: d.kch_id, ok: false, retryable: true, congestion: true,
              timed_out: res.timedOut, straggler_cut: Boolean(res.stragglerCut),
              code: res.stragglerCut ? 'STRAGGLER' : (res.timedOut ? 'TIMEOUT' : 'NET'),
              msg: res.stragglerCut
                ? '退课响应较慢，先回传已完成结果并校对重试'
                : (res.timedOut ? '退课请求超时（高并发拥堵）' : ('网络异常：' + (res.error?.message || String(res.error)))),
              elapsed_ms: res.elapsedMs
            }};
          }}
          const {{ resp, rawText, elapsedMs }} = res;
          if (!resp.ok) {{
            return Object.assign({{ jxb_id: d.jxb_id, kch_id: d.kch_id }}, classifyHttpFailure(resp.status, resp, rawText, elapsedMs));
          }}
          if (isLoginResponse(resp, rawText)) {{
            return {{
              jxb_id: d.jxb_id, kch_id: d.kch_id, ok: false, retryable: true, auth_expired: true,
              code: 'AUTH', msg: '教务登录态疑似失效，请检查教务页', elapsed_ms: elapsedMs
            }};
          }}
          if (!rawText || rawText[0] === '<' || /<html/i.test(rawText.slice(0, 200))) {{
            if (isRiskBlockText(rawText.slice(0, 1200))) {{
              return {{
                jxb_id: d.jxb_id, kch_id: d.kch_id, ok: false, retryable: false, risk_blocked: true,
                code: 'RISK_HTML', msg: '教务返回安全拦截/验证码页面，已自动熔断保护', elapsed_ms: elapsedMs
              }};
            }}
            if (isRateLimitText(rawText.slice(0, 1200))) {{
              return {{
                jxb_id: d.jxb_id, kch_id: d.kch_id, ok: false, retryable: true, congestion: true, rate_limited: true,
                code: 'RATE_HTML', msg: '教务提示访问过于频繁，自动降速退避', elapsed_ms: elapsedMs
              }};
            }}
            const is404Html = /404|not found/i.test(rawText.slice(0, 400));
            return {{
              jxb_id: d.jxb_id, kch_id: d.kch_id, ok: false, retryable: true, congestion: true, is_404: is404Html,
              code: is404Html ? '404_HTML' : 'HTML',
              msg: is404Html ? '教务返回 404 页面，自动重试中' : '教务返回异常 HTML 页面（高并发拥堵），自动重试中',
              elapsed_ms: elapsedMs
            }};
          }}
          let data = rawText;
          try {{ data = JSON.parse(rawText); }} catch (e) {{}}
          const code = String(data).trim();
          if (code === '1') {{
            return {{ jxb_id: d.jxb_id, kch_id: d.kch_id, ok: true, retryable: false, code: '1', msg: '退课成功', elapsed_ms: elapsedMs }};
          }}
          if (isRiskBlockText(code)) {{
            return {{
              jxb_id: d.jxb_id, kch_id: d.kch_id, ok: false, retryable: false, risk_blocked: true,
              code: 'RISK', msg: code.slice(0, 120), elapsed_ms: elapsedMs
            }};
          }}
          if (isRateLimitText(code)) {{
            return {{
              jxb_id: d.jxb_id, kch_id: d.kch_id, ok: false, retryable: true, congestion: true, rate_limited: true,
              code: 'RATE_LIMIT', msg: code.slice(0, 120), elapsed_ms: elapsedMs
            }};
          }}
          if (code === '2' || code === '3') {{
            return {{
              jxb_id: d.jxb_id, kch_id: d.kch_id, ok: false, retryable: true, congestion: true, code,
              msg: code === '2' ? '服务器繁忙' : '服务器未知异常', elapsed_ms: elapsedMs
            }};
          }}
          if (code === '4' || code === '5') {{
            return {{
              jxb_id: d.jxb_id, kch_id: d.kch_id, ok: false, retryable: true, needs_refresh: true, validation_error: true, code,
              msg: code === '5' ? '页面校验超时，降速校对后重试' : '访问校验未通过，降速校对后重试', elapsed_ms: elapsedMs
            }};
          }}
          if (/未选|不存在|已退/.test(code)) {{
            return {{ jxb_id: d.jxb_id, kch_id: d.kch_id, ok: true, retryable: false, code: 'ALREADY_DROPPED', msg: '该课程已不在已选列表', elapsed_ms: elapsedMs }};
          }}
          if (/未到|尚未|未开放|不在.*选课时间|选课未开始/.test(code)) {{
            return {{ jxb_id: d.jxb_id, kch_id: d.kch_id, ok: false, retryable: true, not_open_yet: true, code: 'NOT_OPEN', msg: code.slice(0, 120), elapsed_ms: elapsedMs }};
          }}
          if (/不可退|禁止退|不允许退/.test(code)) {{
            return {{ jxb_id: d.jxb_id, kch_id: d.kch_id, ok: false, retryable: false, permanent: true, code: 'FORBIDDEN', msg: code.slice(0, 120), elapsed_ms: elapsedMs }};
          }}
          return {{
            jxb_id: d.jxb_id, kch_id: d.kch_id, ok: false, retryable: true, congestion: true,
            code: code.slice(0, 32), msg: code.slice(0, 120) || '退课返回未知响应', elapsed_ms: elapsedMs
          }};
        }}

        async function runEnroll(e) {{
          if (waveHaltReason) {{
            return {{
              jxb_id: e.jxb_id, kch_id: e.kch_id, ok: false, retryable: true, skipped_wave_halt: true,
              flag: 'WAVE_HALT', msg: '本轮触发保护/未开放，暂停剩余请求', elapsed_ms: 0
            }};
          }}
          const params = new URLSearchParams({{
            jxb_ids: e.do_jxb_id || e.jxb_id || '',
            kch_id: e.kch_id || '',
            kcmc: e.kcmc || '',
            rwlx: domRwlx,
            rlkz: rlkz,
            cdrlkz: cdrlkz,
            rlzlkz: rlzlkz,
            sxbj: sxbj,
            xxkbj: e.xxkbj || '0',
            qz: '0',
            cxbj: e.cxbj || '0',
            xkkz_id: e.fresh_xkkz_id || domXkkz || e.xkkz_id || '',
            njdm_id: domNjdm,
            zyh_id: domZyh,
            kklxdm: e.kklxdm || domKklxdm || '',
            xklc: domXklc,
            xkxnm: xnm,
            xkxqm: xqm,
            jcxx_id: ''
          }});
          const res = await fetchWithTimeout(
            '/jwglxt/xsxk/zzxkyzbjk_xkBcZyZzxkYzb.html?gnmkdm=' + encodeURIComponent(gnmkdm),
            params.toString()
          );
          if (res.error) {{
            return {{
              jxb_id: e.jxb_id, kch_id: e.kch_id, ok: false, retryable: true, congestion: true,
              timed_out: res.timedOut, straggler_cut: Boolean(res.stragglerCut),
              flag: res.stragglerCut ? 'STRAGGLER' : (res.timedOut ? 'TIMEOUT' : 'NET'),
              msg: res.stragglerCut
                ? '选课响应较慢，先回传已完成结果并校对重试'
                : (res.timedOut ? '选课请求超时（高并发拥堵）' : ('网络异常：' + (res.error?.message || String(res.error)))),
              elapsed_ms: res.elapsedMs
            }};
          }}
          const {{ resp, rawText, elapsedMs }} = res;
          if (!resp.ok) {{
            return Object.assign({{ jxb_id: e.jxb_id, kch_id: e.kch_id }}, classifyHttpFailure(resp.status, resp, rawText, elapsedMs));
          }}
          if (isLoginResponse(resp, rawText)) {{
            return {{
              jxb_id: e.jxb_id, kch_id: e.kch_id, ok: false, retryable: true, auth_expired: true,
              flag: 'AUTH', msg: '教务登录态疑似失效，请检查教务页', elapsed_ms: elapsedMs
            }};
          }}
          if (!rawText || rawText[0] === '<' || /<html/i.test(rawText.slice(0, 200))) {{
            if (isRiskBlockText(rawText.slice(0, 1200))) {{
              return {{
                jxb_id: e.jxb_id, kch_id: e.kch_id, ok: false, retryable: false, risk_blocked: true,
                flag: 'RISK_HTML', msg: '教务返回安全拦截/验证码页面，已自动熔断保护', elapsed_ms: elapsedMs
              }};
            }}
            if (isRateLimitText(rawText.slice(0, 1200))) {{
              return {{
                jxb_id: e.jxb_id, kch_id: e.kch_id, ok: false, retryable: true, congestion: true, rate_limited: true,
                flag: 'RATE_HTML', msg: '教务提示访问过于频繁，自动降速退避', elapsed_ms: elapsedMs
              }};
            }}
            const is404Html = /404|not found/i.test(rawText.slice(0, 400));
            return {{
              jxb_id: e.jxb_id, kch_id: e.kch_id, ok: false, retryable: true, congestion: true, is_404: is404Html,
              flag: is404Html ? '404_HTML' : 'HTML',
              msg: is404Html ? '教务返回 404 页面，自动重试中' : '教务返回异常 HTML 页面（高并发拥堵），自动重试中',
              elapsed_ms: elapsedMs
            }};
          }}
          let data;
          try {{
            data = JSON.parse(rawText);
          }} catch (err) {{
            return {{
              jxb_id: e.jxb_id, kch_id: e.kch_id, ok: false, retryable: true, congestion: true,
              flag: 'BAD_JSON', msg: '教务返回非 JSON 响应（高并发拥堵），自动重试中', elapsed_ms: elapsedMs
            }};
          }}
          const flag = String((data && data.flag) != null ? data.flag : '');
          const msg = String((data && data.msg) || '').trim();
          if (flag === '1' || flag === '6' || flag === '3') {{
            return {{ jxb_id: e.jxb_id, kch_id: e.kch_id, ok: true, retryable: false, flag, msg: msg || '选课成功', elapsed_ms: elapsedMs }};
          }}
          if (isRiskBlockText(msg)) {{
            return {{
              jxb_id: e.jxb_id, kch_id: e.kch_id, ok: false, retryable: false, risk_blocked: true,
              flag: flag || 'RISK', msg, elapsed_ms: elapsedMs
            }};
          }}
          if (isRateLimitText(msg)) {{
            return {{
              jxb_id: e.jxb_id, kch_id: e.kch_id, ok: false, retryable: true, congestion: true, rate_limited: true,
              flag: flag || 'RATE_LIMIT', msg, elapsed_ms: elapsedMs
            }};
          }}
          if (/已选|不可重复|重复选课/.test(msg)) {{
            return {{ jxb_id: e.jxb_id, kch_id: e.kch_id, ok: true, retryable: false, flag: flag || 'ALREADY', msg, elapsed_ms: elapsedMs }};
          }}
          if (flag === '-1' || /无余量|已满|人数已满|超过容量|名额已满/.test(msg)) {{
            return {{
              jxb_id: e.jxb_id, kch_id: e.kch_id, ok: false, retryable: false, full: true, flag: flag || '-1',
              msg: msg ? ('已无余量：' + msg) : '该教学班已无余量', elapsed_ms: elapsedMs
            }};
          }}
          if (/未到|尚未开始|未开放|不在.*选课时间|选课未开始/.test(msg)) {{
            return {{
              jxb_id: e.jxb_id, kch_id: e.kch_id, ok: false, retryable: true, not_open_yet: true,
              flag, msg: msg || '选课尚未开放', elapsed_ms: elapsedMs
            }};
          }}
          if (/学分|上限|超出.*学分/.test(msg)) {{
            return {{
              jxb_id: e.jxb_id, kch_id: e.kch_id, ok: false, retryable: true, credit_limit: true,
              flag, msg, elapsed_ms: elapsedMs
            }};
          }}
          if (flag === '2' || /时间冲突|上课时间冲突/.test(msg)) {{
            return {{
              jxb_id: e.jxb_id, kch_id: e.kch_id, ok: false, retryable: true, conflict: true,
              flag: flag || '2', msg: '上课时间冲突：' + msg, elapsed_ms: elapsedMs
            }};
          }}
          if (/校验|非法|失效|教学班.*不存在|参数/.test(msg)) {{
            return {{
              jxb_id: e.jxb_id, kch_id: e.kch_id, ok: false, retryable: true, needs_refresh: true,
              validation_error: /非法|校验/.test(msg),
              flag, msg, elapsed_ms: elapsedMs
            }};
          }}
          if (/繁忙|超时|拥堵|稍后|重试|并发|锁定|排队|异常|404/.test(msg)) {{
            return {{
              jxb_id: e.jxb_id, kch_id: e.kch_id, ok: false, retryable: true, congestion: true,
              flag, msg, elapsed_ms: elapsedMs
            }};
          }}
          if (/不符合|不满足|限制|先修|面向|年级|专业|校区|禁选/.test(msg)) {{
            return {{
              jxb_id: e.jxb_id, kch_id: e.kch_id, ok: false, retryable: false, permanent: true,
              flag, msg, elapsed_ms: elapsedMs
            }};
          }}
          return {{
            jxb_id: e.jxb_id, kch_id: e.kch_id, ok: false, retryable: true, congestion: true,
            flag, msg: msg || ('选课未成功 (flag=' + flag + ')'), elapsed_ms: elapsedMs
          }};
        }}

        // Launch drops ahead of unblocked enrolls (priority 1 vs 0), and place newly unblocked
        // chained enrolls at priority 10 so they grab the freed slot BEFORE tail items!
        const dropIdSet = new Set(dropsInput.map((d) => d.jxb_id));
        const dependentsByDrop = new Map();
        const enrollPromises = new Array(enrollsInput.length);
        const dropPromises = new Map();

        for (const d of dropsInput) {{
          dropPromises.set(d.jxb_id, enqueueJob(async () => {{
            const out = await runDrop(d);
            const deps = dependentsByDrop.get(d.jxb_id) || [];
            for (const tracker of deps) {{
              if (tracker.settled) continue;
              if (!out || !out.ok) {{
                tracker.failed = true;
                tracker.settled = true;
                pendingChainWaiters--;
                tracker.resolve({{
                  jxb_id: tracker.enroll.jxb_id, kch_id: tracker.enroll.kch_id, ok: false, retryable: true,
                  skipped_waiting_drop: true, msg: '等待前置退课完成后立即选入', elapsed_ms: 0
                }});
              }} else {{
                tracker.remaining--;
                if (tracker.remaining === 0) {{
                  tracker.settled = true;
                  pendingChainWaiters--;
                  // Synchronously place at front of queue BEFORE finally -> drainQueue() runs!
                  enqueueJob(() => runEnroll(tracker.enroll), 10).then(tracker.resolve, tracker.reject);
                }}
              }}
            }}
            return out;
          }}, 1));
        }}

        for (let idx = 0; idx < enrollsInput.length; idx++) {{
          const e = enrollsInput[idx];
          const blockers = Array.isArray(e.blocked_by) ? e.blocked_by : [];
          if (!blockers.length) {{
            enrollPromises[idx] = enqueueJob(() => runEnroll(e), 0);
            continue;
          }}
          if (!blockers.every((id) => dropIdSet.has(id))) {{
            enrollPromises[idx] = Promise.resolve({{
              jxb_id: e.jxb_id, kch_id: e.kch_id, ok: false, retryable: true,
              skipped_waiting_drop: true, msg: '等待冲突课程退选完成', elapsed_ms: 0
            }});
            continue;
          }}
          pendingChainWaiters++;
          let resolveEnroll;
          let rejectEnroll;
          enrollPromises[idx] = new Promise((res, rej) => {{ resolveEnroll = res; rejectEnroll = rej; }});
          const tracker = {{
            enroll: e,
            remaining: blockers.length,
            failed: false,
            settled: false,
            resolve: resolveEnroll,
            reject: rejectEnroll
          }};
          for (const bId of blockers) {{
            if (!dependentsByDrop.has(bId)) dependentsByDrop.set(bId, []);
            dependentsByDrop.get(bId).push(tracker);
          }}
        }}

        // Kick off initial wave dispatch
        drainQueue();

        try {{
          const [drop_results, enroll_results] = await Promise.all([
            Promise.all(dropsInput.map((d) => dropPromises.get(d.jxb_id))),
            Promise.all(enrollPromises)
          ]);
          return {{
            drop_results,
            enroll_results,
            wave_elapsed_ms: Math.round(performance.now() - waveStart),
            server_date: latestServerDate
          }};
        }} finally {{
          clearStragglerTimer();
        }}
        """
        return self._run_async_job(body_js, timeout_sec=outer_timeout_sec, expected_generation=expected_generation)
