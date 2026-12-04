from __future__ import annotations

import json
import re
import time
import uuid
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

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
  const cleanMulti = (el) => ((el && (el.innerText || el.textContent)) || '')
    .split('\n').map(s => s.trim()).filter(Boolean).join('\n');

  const rows = document.querySelectorAll('tr.body_tr');
  const out = [];
  for (let i = 0; i < rows.length; i++) {
    const row = rows[i];
    const rawId = row.id ? row.id.replace(/^tr_/, '') : '';
    const jxb_id = rawId || clean(row.querySelector('.jxb_id')) || clean(row.querySelector('td:first-child'));
    const do_jxb_id = clean(row.querySelector('.do_jxb_id')) || jxb_id;
    const kch_id = clean(row.querySelector('.kch_id'));
    if (!jxb_id || !kch_id) continue;

    const panel = row.closest('.panel');
    const kcmcRaw = clean(panel && panel.querySelector('.kcmc a')) || clean(row.querySelector('.jxbmc')).replace(/-\d+$/, '');
    const jxbmc = clean(row.querySelector('.jxbmc')) || kcmcRaw;
    const credits = parseFloat(clean(row.querySelector('.jxbxf')) || '0') || 0;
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
    const ref_enrolled = parseInt(clean(row.querySelector('.rsxx .jxbrs')) || '0', 10) || 0;
    const capacity = parseInt(clean(row.querySelector('.rsxx .jxbrl')) || '0', 10) || 0;
    const kklxdm = clean(row.querySelector('.kklxdm')) || ((document.getElementById('kklxdm') || {}).value || '');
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


def _wrap_async_job(job_id: str, async_body_js: str) -> str:
    """Wrap an async JS body into a polled job stored in window.__SHU_HELPER_JOBS__."""
    return f"""
(function() {{
  window.__SHU_HELPER_JOBS__ = window.__SHU_HELPER_JOBS__ || {{}};
  const jobId = {json.dumps(job_id)};
  window.__SHU_HELPER_JOBS__[jobId] = {{ done: false, ok: false, data: null, error: null }};
  (async function() {{
    try {{
      const result = await (async function() {{
        {async_body_js}
      }})();
      window.__SHU_HELPER_JOBS__[jobId] = {{ done: true, ok: true, data: result, error: null }};
    }} catch (err) {{
      window.__SHU_HELPER_JOBS__[jobId] = {{
        done: true,
        ok: false,
        data: null,
        error: (err && err.message) ? err.message : String(err)
      }};
    }}
  }})();
  return jobId;
}})();
"""


class ShuPortalBridge:
    """
    Execute same-origin requests in the embedded SHU view.
    Poll page-local jobs from Python to retrieve the results of async fetch calls.
    """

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

    def _run_async_job(self, async_body_js: str, timeout_sec: float = 30.0) -> dict[str, Any]:
        job_id = f"job_{uuid.uuid4().hex[:12]}"
        self.portal.evaluate_js(_wrap_async_job(job_id, async_body_js))

        poll_js = f"""
        (function() {{
          const jobs = window.__SHU_HELPER_JOBS__ || {{}};
          const job = jobs[{json.dumps(job_id)}];
          if (!job) return JSON.stringify({{ done: true, ok: false, error: '任务状态丢失（可能页面已刷新或跳转）' }});
          if (!job.done) return JSON.stringify({{ done: false }});
          delete jobs[{json.dumps(job_id)}];
          return JSON.stringify(job);
        }})();
        """

        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            res = self._eval_json(poll_js)
            if res.get("done"):
                if not res.get("ok"):
                    raise RuntimeError(res.get("error") or "WebView 异步执行失败")
                return res.get("data") if isinstance(res.get("data"), dict) else {"result": res.get("data")}
            time.sleep(0.08)

        raise TimeoutError(f"教务页面请求超时（>{timeout_sec:.0f}s）")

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
        const trs = doc.querySelectorAll('table.formlist tbody tr');
        const tiers = [];
        let preset_count = 0, plan_count = 0, senior_count = 0, other_count = 0, total_real = 0;
        let hasTotal = false;
        let my_tier = '';

        for (let i = 0; i < trs.length; i++) {{
          const tds = trs[i].querySelectorAll('td');
          if (tds.length < 2) continue;
          const label = (tds[0].textContent || '').replace(/\\s+/g, ' ').trim();
          const val = parseInt((tds[1].textContent || '').trim(), 10) || 0;
          const star = tds[2] ? (tds[2].textContent || '').trim() : '';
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
        return self._run_async_job(body_js, timeout_sec=20.0)

    def search_courses(self, keyword: str, max_courses: int = 8) -> dict[str, Any]:
        """Search courses via SHU's live PartDisplay + JxbWithKch APIs inside the WebView."""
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
          kspage: '1',
          jspage: '40'
        }}));
        if (kw) {{
          partParams.set('filter_list[0]', kw);
        }}

        const partResp = await fetch('/jwglxt/xsxk/zzxkyzb_cxZzxkYzbPartDisplay.html?gnmkdm=' + encodeURIComponent(gnmkdm), {{
          method: 'POST',
          credentials: 'same-origin',
          headers: {{
            'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
            'X-Requested-With': 'XMLHttpRequest'
          }},
          body: partParams.toString()
        }});
        if (!partResp.ok) throw new Error('课程列表查询失败 HTTP ' + partResp.status);
        const partJson = await partResp.json();
        if (!partJson || partJson === 0 || partJson.flag === '0') {{
          throw new Error((partJson && partJson.msg) || '课程查询被拒绝，请确认登录态正常');
        }}
        const tmpList = partJson.tmpList || [];
        if (tmpList.length === 0) {{
          return {{ courses: [], classes: [] }};
        }}

        // Group metadata by kch_id
        const metaByJxb = {{}};
        const courseMap = new Map();
        for (let i = 0; i < tmpList.length; i++) {{
          const m = tmpList[i];
          if (!m || !m.kch_id) continue;
          metaByJxb[m.jxb_id] = m;
          if (!courseMap.has(m.kch_id) && courseMap.size < maxCourses) {{
            courseMap.set(m.kch_id, {{
              kch_id: m.kch_id,
              kcmc: m.kcmc || '',
              credits: parseFloat(m.xf || m.jxbxf || '0') || 0,
              cxbj: m.cxbj || '0',
              fxbj: m.fxbj || '0',
              xxkbj: m.xxkbj || '0',
              dzm: m.dzm || '',
              kklxdm: m.kklxdm || val('kklxdm')
            }});
          }}
        }}

        const sleep = (ms) => new Promise(r => setTimeout(r, ms));
        const allClasses = [];
        const courseEntries = Array.from(courseMap.values());

        for (let ci = 0; ci < courseEntries.length; ci++) {{
          const cm = courseEntries[ci];
          const jxbParams = new URLSearchParams(Object.assign({{}}, baseParams, {{
            kch_id: cm.kch_id,
            cxbj: cm.cxbj,
            fxbj: cm.fxbj,
            dzm: encodeURIComponent(cm.dzm || '')
          }}));
          if (kw) jxbParams.set('filter_list[0]', kw);

          const jxbResp = await fetch('/jwglxt/xsxk/zzxkyzbjk_cxJxbWithKchZzxkYzb.html?gnmkdm=' + encodeURIComponent(gnmkdm), {{
            method: 'POST',
            credentials: 'same-origin',
            headers: {{
              'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
              'X-Requested-With': 'XMLHttpRequest'
            }},
            body: jxbParams.toString()
          }});
          if (!jxbResp.ok) continue;
          const jxbList = await jxbResp.json();
          if (Array.isArray(jxbList)) {{
            for (let j = 0; j < jxbList.length; j++) {{
              const d = jxbList[j];
              const m = metaByJxb[d.jxb_id] || {{}};
              // Parse jsxx like "10012632/朱亭锦/讲师"
              let teacher_id = '', teacher = '', teacher_title = '';
              if (d.jsxx) {{
                const firstT = String(d.jsxx).split(';')[0];
                const parts = firstT.split('/');
                teacher_id = (parts[0] || '').trim();
                teacher = (parts[1] || parts[0] || '').trim();
                teacher_title = (parts[2] || '').trim();
              }}
              const cleanHtml = (s) => String(s || '').replace(/<br\\s*\\/?>/gi, '\\n').replace(/<[^>]+>/g, '').trim();
              allClasses.push({{
                jxb_id: d.jxb_id || m.jxb_id || '',
                do_jxb_id: d.do_jxb_id || d.jxb_id || m.jxb_id || '',
                kch_id: cm.kch_id,
                kcmc: cm.kcmc || m.kcmc || '',
                jxbmc: m.jxbmc || d.jxbmc || (cm.kcmc + '-' + (j + 1)),
                credits: parseFloat(d.xf || cm.credits || '0') || 0,
                teacher,
                teacher_title,
                teacher_id,
                schedule_text: cleanHtml(d.sksj),
                location: cleanHtml(d.jxdd),
                campus: d.xqumc || '',
                college: d.kkxymc || '',
                remark: cleanHtml(d.xkbz),
                teaching_mode: d.jxms || '',
                capacity: parseInt(d.jxbrl || '0', 10) || 0,
                ref_enrolled: parseInt(d.yxzrs || '0', 10) || 0,
                kklxdm: m.kklxdm || cm.kklxdm || val('kklxdm'),
                xkkz_id: xkkz_id,
                cxbj: cm.cxbj || '0',
                xxkbj: cm.xxkbj || '0',
                source: 'live_search'
              }});
            }}
          }}
          if (ci < courseEntries.length - 1) await sleep(200);
        }}

        return {{ courses: courseEntries, classes: allClasses }};
        """
        return self._run_async_job(body_js, timeout_sec=45.0)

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
        const selected = data.map((m) => {
          let teacher_id = '', teacher = '', teacher_title = '';
          if (m.jsxx) {
            const parts = String(m.jsxx).split(';')[0].split('/');
            teacher_id = (parts[0] || '').trim();
            teacher = (parts[1] || parts[0] || '').trim();
            teacher_title = (parts[2] || '').trim();
          }
          return {
            jxb_id: m.jxb_id || m.t_jxb_id || '',
            do_jxb_id: m.do_jxb_id || m.jxb_id || m.t_jxb_id || '',
            kch_id: m.t_kch_id || m.kch_id || '',
            kcmc: m.kcmc || '',
            jxbmc: m.jxbmc || m.kcmc || '',
            credits: parseFloat(m.xf || m.jxbxf || '0') || 0,
            teacher,
            teacher_title,
            teacher_id,
            schedule_text: cleanHtml(m.sksj),
            location: cleanHtml(m.jxdd),
            sxbj: String(m.sxbj || ''),
            is_preset: String(m.zixf || '') === '0' || String(m.sxbj || '') === '1',
            status_label: String(m.zixf || '') === '0' ? '系统调整/预置' : (String(m.sxbj || '') === '1' ? '已选上' : '待筛选'),
            isktk: String(m.isktk || '1'),
            cxbj: String(m.cxbj || '0'),
            kklxdm: String(m.kklxdm || ''),
            xkkz_id: String(m.xkkz_id || val('xkkz_id')),
            jxbzls: parseInt(m.jxbzls || '1', 10) || 1
          };
        });
        return { selected };
        """
        res = self._run_async_job(body_js, timeout_sec=20.0)
        return list(res.get("selected") or [])

    def resolve_fresh_do_jxb_id(self, kch_id: str, jxb_id: str) -> dict[str, Any]:
        """Re-query JxbWithKch right before enrolling so do_jxb_id is guaranteed fresh."""
        res = self.search_courses(kch_id, max_courses=3)
        for cls in res.get("classes") or []:
            if cls.get("jxb_id") == jxb_id:
                return cls
        return {}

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
