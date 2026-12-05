from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from .schedule_parser import SCHEDULE_SEGMENT_PATTERN, WEEKDAY_MAP

SHU_PORTAL_URL = "https://jwxt.shu.edu.cn/"
SHU_XK_PATH_KEYWORD = "zzxkyzb_cxZzxkYzbIndex.html"
_COURSE_SELECTION_PATH = f"/jwglxt/xsxk/{SHU_XK_PATH_KEYWORD}"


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
  const isXkPage = Boolean(xnmEl && xqmEl && xkkzEl && xnmEl.value && xqmEl.value);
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

    def __init__(self, portal: Any) -> None:
        self.portal = portal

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
        self, async_body_js: str, timeout_sec: float = 30.0, *, request_timeout_sec: float = 0
    ) -> dict[str, Any]:
        result = self.portal.evaluate_async_js(
            f"""
            const requestTimeout = {round(request_timeout_sec * 1000)};
            let fallbackTimer;
            let requestSignal;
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
                {async_body_js}
              }})();
              return {{ ok: true, data }};
            }} catch (error) {{
              const message = requestSignal?.aborted
                ? '教务查询超时，请稍后重试'
                : error?.message || String(error);
              return {{ ok: false, error: message }};
            }} finally {{
              if (fallbackTimer !== undefined) clearTimeout(fallbackTimer);
            }}
            """,
            timeout_sec,
        )
        if not isinstance(result, dict) or not result.get("ok"):
            message = result.get("error") if isinstance(result, dict) else None
            raise RuntimeError(message or "WebView 异步执行失败")
        data = result.get("data")
        return data if isinstance(data, dict) else {"result": data}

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
        const resp = await fetch(url, {{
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
        return self._run_async_job(body_js, timeout_sec=9.0, request_timeout_sec=7.0)

    def search_courses(
        self,
        keyword: str,
        max_courses: int = 8,
        *,
        schedule_filter: dict[str, int | bool] | None = None,
        search_offset: int = 1,
        exact_course: str = "",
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
          const res = await fetch('/jwglxt/xsxk/' + endpoint + '?gnmkdm=' + encodeURIComponent(gnmkdm), {{
            method: 'POST',
            credentials: 'same-origin',
            signal: requestSignal,
            headers: {{
              'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
              'X-Requested-With': 'XMLHttpRequest'
            }},
            body: params.toString()
          }});
          if (!res.ok) {{
            if (res.status === 429 || res.status === 401 || res.status === 403) {{
              stopReason = res.status === 429
                ? '教务请求过于频繁，请稍后再试'
                : '教务登录状态已失效，请返回教务页确认';
              throw new Error(stopReason);
            }}
            throw new Error(label + '失败（HTTP ' + res.status + '）');
          }}
          try {{
            return await res.json();
          }} catch (error) {{
            if (requestSignal.aborted) throw error;
            if (res.redirected) stopReason = '教务登录状态已失效，请返回教务页确认';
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
            if (!classId) continue;
            const m = metaByJxb.get(classId) || {{}};
            const schedule = cleanHtml(d.sksj) || cleanHtml(m.sksj);
            if (!matchesSchedule(schedule)) continue;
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
              do_jxb_id: d.do_jxb_id || d.jxb_id || m.jxb_id || '',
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
              capacity: posInt(d.jxbrl, m.jxbrl, d.zrl, m.zrl, d.rl, m.rl, d.jxbzrl, m.jxbzrl),
              ref_enrolled: nonNegInt(d.yxzrs, d.jxbrs, m.yxzrs, m.jxbrs),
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
        while (ci < limit && courses.length < maxCourses && !stopReason && !requestSignal.aborted) {{
          const count = Math.min(3, limit - ci, maxCourses - courses.length);
          const pending = [];
          for (let j = 0; j < count; j++) {{
            const wait = nextStart - performance.now();
            if (wait > 0) await new Promise(resolve => setTimeout(resolve, Math.ceil(wait)));
            if (stopReason || requestSignal.aborted) break;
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
        return self._run_async_job(body_js, timeout_sec=20.0, request_timeout_sec=14.0)

    def fetch_selected_courses(self) -> list[dict[str, Any]]:
        """Fetch live currently selected courses directly from SHU ChoosedDisplay API."""
        body_js = r"""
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

        const resp = await fetch('/jwglxt/xsxk/zzxkyzb_cxZzxkYzbChoosedDisplay.html?gnmkdm=' + encodeURIComponent(gnmkdm), {
          method: 'POST',
          credentials: 'same-origin',
          headers: {
            'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
            'X-Requested-With': 'XMLHttpRequest'
          },
          body: params.toString()
        });
        if (!resp.ok) throw new Error('已选课表查询失败 HTTP ' + resp.status);
        const data = await resp.json();
        if (!Array.isArray(data)) return { selected: [] };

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
            do_jxb_id: m.do_jxb_id || jxb_id,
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
        res = self._run_async_job(body_js, timeout_sec=20.0)
        return list(res.get("selected") or [])

    def fetch_course_classes_by_code(self, kch_id: str) -> dict[str, dict[str, Any]]:
        """Query all teaching classes for an exact course code, keyed by jxb_id."""
        if not kch_id:
            return {}
        res = self.search_courses(kch_id, max_courses=1, exact_course=kch_id)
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

        const resp = await fetch('/jwglxt/xsxk/zzxkyzb_tuikBcZzxkYzb.html?gnmkdm=' + encodeURIComponent(gnmkdm), {{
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

        const resp = await fetch('/jwglxt/xsxk/zzxkyzbjk_xkBcZyZzxkYzb.html?gnmkdm=' + encodeURIComponent(gnmkdm), {{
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
