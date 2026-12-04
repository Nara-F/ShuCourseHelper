(() => {
  'use strict';

  const PERIOD_HEIGHT = 46;
  const DAYS = ['星期一', '星期二', '星期三', '星期四', '星期五', '星期六', '星期日'];

  const appState = {
    mode: 'round1', // round1 | round2
    portalVisible: false,
    portalReady: false,
    courses: [],
    arrangements: [],
    previewRank: null, // null = show all pre-imported courses
    activeTab: 'arrangements',
    liveCandidates: [],
    scanCandidates: [],
    detailJxbId: null,
    pendingApplyJxbIds: null,
  };

  // -------------------------
  // Bridge Helper
  // -------------------------
  function api() {
    if (!window.pywebview || !window.pywebview.api) {
      throw new Error('桌面桥接尚未就绪，请稍候...');
    }
    return window.pywebview.api;
  }

  function esc(str) {
    return String(str ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function toast(msg, type = 'info') {
    const box = document.getElementById('toast-box');
    const el = document.createElement('div');
    el.className = `toast ${type}`;
    el.textContent = msg;
    box.appendChild(el);
    setTimeout(() => el.remove(), 3400);
  }

  function desireLabel(d) {
    if (d === 'must') return '特别想要';
    if (d === 'optional') return '可灵活丢弃';
    return '一般';
  }

  function pBadgeClass(p) {
    if (p === null || p === undefined) return 'mini-p-na';
    if (p >= 0.8) return 'mini-p-high';
    if (p >= 0.4) return 'mini-p-mid';
    return 'mini-p-low';
  }

  function pText(prob) {
    if (!prob || prob.p === null || prob.p === undefined) return 'p:待采';
    return `p:${prob.p_percent.toFixed(0)}%`;
  }

  // -------------------------
  // State Sync & Rendering
  // -------------------------
  function applyAppState(st) {
    if (!st) return;
    appState.mode = st.mode || 'round1';
    appState.portalVisible = Boolean(st.portal_visible);
    appState.courses = st.courses || [];
    appState.arrangements = st.arrangements || [];

    if (appState.mode === 'round2') {
      appState.previewRank = null;
      if (appState.activeTab === 'arrangements') {
        appState.activeTab = 'pool';
      }
    } else if (appState.previewRank !== null) {
      const stillExists = appState.arrangements.some((a) => a.rank === appState.previewRank);
      if (!stillExists) appState.previewRank = null;
    }

    renderModeUI();
    renderPortalButton();
    renderTimetable();
    renderSidebar();
  }

  function renderModeUI() {
    document.getElementById('btn-mode-round1').classList.toggle('active', appState.mode === 'round1');
    document.getElementById('btn-mode-round2').classList.toggle('active', appState.mode === 'round2');

    const tabArr = document.getElementById('tab-arrangements');
    const tabR2 = document.getElementById('tab-round2');
    if (appState.mode === 'round2') {
      tabArr.classList.add('hidden');
      tabR2.classList.remove('hidden');
    } else {
      tabArr.classList.remove('hidden');
      tabR2.classList.add('hidden');
    }

    switchSidebarTab(appState.activeTab);
  }

  function switchSidebarTab(tab) {
    if (appState.mode === 'round2' && tab === 'arrangements') tab = 'pool';
    if (appState.mode === 'round1' && tab === 'round2') tab = 'arrangements';
    appState.activeTab = tab;

    document.querySelectorAll('#sidebar-tabs .tab-btn').forEach((b) => {
      b.classList.toggle('active', b.dataset.tab === tab);
    });
    ['arrangements', 'pool', 'round2'].forEach((id) => {
      document.getElementById(`pane-${id}`).classList.toggle('active', id === tab);
    });
  }

  function renderPortalButton() {
    const btn = document.getElementById('btn-toggle-portal');
    btn.textContent = appState.portalVisible ? '🌐 隐藏教务窗口' : '🌐 打开教务登录窗';
  }

  window.onPortalVisibilityChanged = (visible) => {
    appState.portalVisible = Boolean(visible);
    renderPortalButton();
  };

  async function refreshPortalStatus(silent = true) {
    try {
      const st = await api().get_portal_status();
      appState.portalReady = Boolean(st.ready);
      appState.portalVisible = Boolean(st.portal_visible);
      renderPortalButton();

      const pill = document.getElementById('portal-status-pill');
      const txt = document.getElementById('portal-status-text');
      if (st.ready) {
        pill.className = 'status-pill ready';
        const termStr = [st.xkxnmc, st.xkxqmc ? st.xkxqmc + '学期' : '', st.xklcmc].filter(Boolean).join(' ');
        txt.textContent = termStr ? `已就绪 · ${termStr}` : '教务选课页已就绪';
      } else if (st.connected && st.url && st.url.includes('jwxt.shu.edu.cn')) {
        pill.className = 'status-pill warn';
        txt.textContent = '已打开教务（请进入选课页）';
      } else {
        pill.className = 'status-pill offline';
        txt.textContent = '教务未登录';
      }
      if (!silent) toast(txt.textContent, st.ready ? 'ok' : 'warn');
    } catch (err) {
      if (!silent) toast('状态检测失败：' + err.message, 'err');
    }
  }

  // -------------------------
  // Timetable Rendering with Overlap Column Packing
  // -------------------------
  function weeksOverlap(wA, wB) {
    if (!wA || !wA.length || !wB || !wB.length) return true;
    const setA = new Set(wA);
    return wB.some((w) => setA.has(w));
  }

  function layoutDayEvents(events) {
    // Sort by start period asc, then longer span first
    events.sort((a, b) => a.start - b.start || (b.end - b.start) - (a.end - a.start));

    // Group into connected overlap clusters (period overlap on same weekday)
    const clusters = [];
    let current = [];
    let clusterMaxEnd = -1;

    for (const ev of events) {
      if (current.length === 0 || ev.start <= clusterMaxEnd) {
        current.push(ev);
        clusterMaxEnd = Math.max(clusterMaxEnd, ev.end);
      } else {
        clusters.push(current);
        current = [ev];
        clusterMaxEnd = ev.end;
      }
    }
    if (current.length) clusters.push(current);

    // Within each cluster, pack into side-by-side columns greedily
    for (const cluster of clusters) {
      const colEnds = [];
      for (const ev of cluster) {
        let placedCol = -1;
        for (let c = 0; c < colEnds.length; c++) {
          if (ev.start > colEnds[c]) {
            placedCol = c;
            colEnds[c] = ev.end;
            break;
          }
        }
        if (placedCol === -1) {
          placedCol = colEnds.length;
          colEnds.push(ev.end);
        }
        ev.col = placedCol;
      }
      const totalCols = Math.max(1, colEnds.length);
      for (const ev of cluster) {
        ev.totalCols = totalCols;
        // Detect real time overlap vs non-overlapping split weeks inside this cluster
        ev.hasRealTimeConflict = false;
        ev.hasSplitWeekShare = false;
        for (const other of cluster) {
          if (other.course.jxb_id === ev.course.jxb_id) continue;
          const periodHit = !(ev.end < other.start || other.end < ev.start);
          if (!periodHit) continue;
          if (weeksOverlap(ev.slot.weeks, other.slot.weeks)) {
            ev.hasRealTimeConflict = true;
          } else {
            ev.hasSplitWeekShare = true;
          }
        }
      }
    }

    return events;
  }

  function renderTimetable() {
    const grid = document.getElementById('timetable-grid');
    const viewBadge = document.getElementById('view-indicator');
    const exitBtn = document.getElementById('btn-exit-preview');

    let visibleCourses = appState.courses;
    if (appState.previewRank !== null && appState.mode === 'round1') {
      const arr = appState.arrangements.find((a) => a.rank === appState.previewRank);
      if (arr) {
        const idSet = new Set(arr.jxb_ids);
        visibleCourses = appState.courses.filter((c) => idSet.has(c.jxb_id));
        viewBadge.textContent = `✨ 预览排列 #${arr.rank}（${arr.total_count} 门 · ${arr.total_credits} 学分 · 联合概率 ${arr.joint_percent}%）`;
        viewBadge.classList.add('previewing');
        exitBtn.classList.remove('hidden');
      }
    } else {
      viewBadge.textContent =
        appState.mode === 'round2'
          ? '⏱ 二轮课表预览（全部预导入课程，含重叠）'
          : '📋 全部预导入课表（含重叠）';
      viewBadge.classList.remove('previewing');
      exitBtn.classList.add('hidden');
    }

    // Count kch duplicates among visibleCourses
    const kchCounts = {};
    for (const c of visibleCourses) {
      if (c.kch_id) kchCounts[c.kch_id] = (kchCounts[c.kch_id] || 0) + 1;
    }

    // Summary chips
    const distinctKch = Object.keys(kchCounts).length;
    const mustCount = visibleCourses.filter((c) => c.desire === 'must').length;
    const sameKchDups = Object.values(kchCounts).filter((n) => n > 1).length;
    const timeConflictCourses = visibleCourses.filter((c) =>
      (c.conflicts || []).some((cf) => cf.reasons.includes('time_overlap'))
    ).length;

    const chips = [
      `<span class="chip">教学班 ${visibleCourses.length}</span>`,
      `<span class="chip">课程数 ${distinctKch}</span>`,
      mustCount ? `<span class="chip chip-red">★特别想要 ${mustCount}</span>` : '',
      sameKchDups ? `<span class="chip chip-purple">同课号候选 ${sameKchDups} 门</span>` : '',
      timeConflictCourses && appState.previewRank === null
        ? `<span class="chip chip-red">⚡含时间重叠 ${timeConflictCourses} 班</span>`
        : '',
    ]
      .filter(Boolean)
      .join('');
    document.getElementById('summary-chips').innerHTML = chips;

    // Build events grouped by day 1..7
    const dayEvents = { 1: [], 2: [], 3: [], 4: [], 5: [], 6: [], 7: [] };
    for (const c of visibleCourses) {
      const slots = c.slots || [];
      for (const slot of slots) {
        if (!dayEvents[slot.day]) continue;
        dayEvents[slot.day].push({
          course: c,
          slot,
          start: slot.start_period,
          end: slot.end_period,
          col: 0,
          totalCols: 1,
          hasRealTimeConflict: false,
          hasSplitWeekShare: false,
        });
      }
    }

    let html = `<div class="tt-corner">节次</div>`;
    for (let d = 0; d < 7; d++) {
      html += `<div class="tt-day-head">${DAYS[d]}</div>`;
    }

    // Period labels column
    html += `<div class="tt-time-col">`;
    for (let p = 1; p <= 13; p++) {
      html += `<div class="tt-period-label">${p}</div>`;
    }
    html += `</div>`;

    // 7 Day columns
    for (let d = 1; d <= 7; d++) {
      const laidOut = layoutDayEvents(dayEvents[d]);
      html += `<div class="tt-day-col">`;
      for (const ev of laidOut) {
        const c = ev.course;
        const top = (ev.start - 1) * PERIOD_HEIGHT + 2;
        const height = Math.max(PERIOD_HEIGHT - 4, (ev.end - ev.start + 1) * PERIOD_HEIGHT - 4);
        const widthPct = 100 / ev.totalCols;
        const leftPct = ev.col * widthPct;
        const isSameKch = c.kch_id && kchCounts[c.kch_id] > 1;
        const prob = c.probability;

        const cls = [
          'tt-card',
          `desire-${c.desire || 'normal'}`,
          ev.hasRealTimeConflict ? 'is-time-conflict' : '',
          isSameKch ? 'is-same-kch' : '',
        ]
          .filter(Boolean)
          .join(' ');

        const badges = [];
        badges.push(`<span class="mini-pill ${pBadgeClass(prob?.p)}">${pText(prob)}</span>`);
        if (ev.hasRealTimeConflict) {
          badges.push(`<span class="mini-pill mini-conflict">⚡重叠</span>`);
        } else if (ev.hasSplitWeekShare) {
          badges.push(`<span class="mini-pill mini-split">错周</span>`);
        }
        if (isSameKch) {
          badges.push(`<span class="mini-pill mini-same">同课号</span>`);
        }

        const suffixMatch = (c.jxbmc || '').match(/-\d+$/);
        const suffix = suffixMatch ? suffixMatch[0] : '';

        html += `
          <div class="${cls}"
               data-jxb="${esc(c.jxb_id)}"
               style="top:${top}px;height:${height}px;left:calc(${leftPct}% + 2px);width:calc(${widthPct}% - 4px);"
               title="${esc(c.jxbmc)} | ${esc(c.teacher)} | ${esc(ev.slot.raw)}">
            <div class="tt-card-title">${c.desire === 'must' ? '★' : ''}${esc(c.kcmc || c.jxbmc)}${esc(suffix)}</div>
            <div class="tt-card-meta">${esc(c.teacher || '未知教师')} · ${esc(ev.slot.week_label || '')}</div>
            ${height >= 72 ? `<div class="tt-card-meta">${esc(c.campus || '')} ${c.breakdown ? `实${c.breakdown.total_real}/${c.capacity}` : `${c.ref_enrolled}/${c.capacity}`}</div>` : ''}
            <div class="tt-card-badges">${badges.join('')}</div>
          </div>
        `;
      }
      html += `</div>`;
    }

    grid.innerHTML = html;
  }

  // -------------------------
  // Sidebar Rendering
  // -------------------------
  function renderSidebar() {
    document.getElementById('badge-arr-count').textContent = String(appState.arrangements.length);
    document.getElementById('badge-pool-count').textContent = String(appState.courses.length);
    renderArrangements();
    renderPool();
    renderRound2();
  }

  function renderArrangements() {
    const box = document.getElementById('arrangements-list');
    if (appState.mode === 'round2') {
      box.innerHTML = '';
      return;
    }
    if (!appState.courses.length) {
      box.innerHTML = `<div class="empty-state">还没有预导入课程。<br/>点击右上角 <b>＋ 导入课程</b>，或先点课表上方 <b>加载示例</b> 体验排列推荐。</div>`;
      return;
    }
    if (!appState.arrangements.length) {
      box.innerHTML = `<div class="empty-state">未能生成有效排列，请检查课程时间格式。</div>`;
      return;
    }

    box.innerHTML = appState.arrangements
      .map((arr) => {
        const isPreview = appState.previewRank === arr.rank;
        const pCls = arr.joint_probability >= 0.6 ? 'good' : arr.joint_probability >= 0.25 ? 'mid' : 'low';
        const rowsHtml = arr.courses
          .map((c) => {
            const pr = c.probability;
            return `
              <div class="arr-course-row">
                <span class="desire-pill ${esc(c.desire)}">${esc(desireLabel(c.desire))}</span>
                <span class="arr-course-name" title="${esc(c.jxbmc)} (${esc(c.teacher)})">${esc(c.jxbmc)}</span>
                <span class="muted">${esc(c.teacher)}</span>
                <span class="mini-pill ${pBadgeClass(pr?.p)}">${pText(pr)}</span>
              </div>
            `;
          })
          .join('');

        return `
          <div class="arr-card ${isPreview ? 'active-preview' : ''}">
            <div class="arr-head">
              <div class="arr-rank">
                <span class="rank-num">#${arr.rank}</span>
                <span>共 ${arr.total_count} 门 · ${arr.total_credits} 学分</span>
              </div>
              <span class="metric-tag ${pCls}" title="所有课程联合选上概率 Π(p)">联合概率 ${arr.joint_percent.toFixed(1)}%</span>
            </div>
            <div class="arr-metrics">
              <span class="metric-tag">★特别想要 ${arr.must_count}</span>
              <span class="metric-tag">一般 ${arr.normal_count}</span>
              ${arr.optional_count ? `<span class="metric-tag">可丢弃 ${arr.optional_count}</span>` : ''}
              <span class="metric-tag" title="排列内课程平均概率">均概率 ${arr.avg_percent.toFixed(1)}%</span>
              ${arr.has_unfetched ? `<span class="metric-tag mid">含未采集明细</span>` : ''}
            </div>
            <div class="arr-courses">${rowsHtml}</div>
            <div class="arr-actions">
              <button class="btn btn-xs btn-secondary btn-arr-preview" data-rank="${arr.rank}">
                ${isPreview ? '✓ 正在课表预览' : '👁 课表预览'}
              </button>
              <button class="btn btn-xs btn-primary btn-arr-apply" data-rank="${arr.rank}">
                🚀 一键选取
              </button>
            </div>
          </div>
        `;
      })
      .join('');
  }

  function renderPool() {
    const box = document.getElementById('pool-list');
    const kw = (document.getElementById('pool-search').value || '').trim().toLowerCase();
    const df = document.getElementById('pool-desire-filter').value;

    const list = appState.courses.filter((c) => {
      if (df !== 'ALL' && c.desire !== df) return false;
      if (kw) {
        const hay = `${c.kch_id} ${c.kcmc} ${c.jxbmc} ${c.teacher} ${c.campus} ${c.schedule_text}`.toLowerCase();
        if (!hay.includes(kw)) return false;
      }
      return true;
    });

    if (!list.length) {
      box.innerHTML = `<div class="empty-state">${
        appState.courses.length ? '没有匹配的课程。' : '课程池为空，点击右上角 <b>＋ 导入课程</b> 添加候选课。'
      }</div>`;
      return;
    }

    box.innerHTML = list
      .map((c) => {
        const pr = c.probability;
        const bd = c.breakdown;
        const sameConfs = (c.conflicts || []).filter((x) => x.reasons.includes('same_course')).length;
        const timeConfs = (c.conflicts || []).filter((x) => x.reasons.includes('time_overlap')).length;
        const bdLine = bd
          ? `实时 ${bd.total_real}/${c.capacity}（预${bd.preset_count} 培${bd.plan_count} 高${bd.senior_count} 其${bd.other_count}）`
          : `列表参考 ${c.ref_enrolled}/${c.capacity}（未采集明细）`;

        return `
          <div class="pool-card desire-${esc(c.desire)}">
            <div class="pool-head">
              <div>
                <div class="pool-title">${esc(c.jxbmc)}</div>
                <div class="muted">${esc(c.kch_id)} · ${c.credits} 学分 · ${esc(c.teacher)} ${esc(c.teacher_title)} · ${esc(c.campus)}</div>
              </div>
              <span class="mini-pill ${pBadgeClass(pr?.p)}">${pText(pr)}</span>
            </div>
            <div class="pool-meta">
              <div>🕒 ${esc((c.schedule_text || '未解析时间').replace(/\n/g, ' / '))}</div>
              <div>📊 ${esc(bdLine)}</div>
              ${
                sameConfs || timeConfs
                  ? `<div style="margin-top:3px;display:flex;gap:5px;flex-wrap:wrap">
                      ${sameConfs ? `<span class="mini-pill mini-same">同课号候选 ×${sameConfs + 1}</span>` : ''}
                      ${timeConfs ? `<span class="mini-pill mini-conflict">⚡时间冲突 ${timeConfs} 门</span>` : ''}
                     </div>`
                  : ''
              }
            </div>
            <div class="pool-foot">
              <select class="select pool-desire-sel" data-jxb="${esc(c.jxb_id)}" style="padding:3px 6px;font-size:11.5px">
                <option value="must" ${c.desire === 'must' ? 'selected' : ''}>★ 特别想要</option>
                <option value="normal" ${c.desire === 'normal' ? 'selected' : ''}>一般（默认）</option>
                <option value="optional" ${c.desire === 'optional' ? 'selected' : ''}>可灵活丢弃</option>
              </select>
              <div style="display:flex;gap:5px">
                <button class="btn btn-xs btn-secondary btn-pool-detail" data-jxb="${esc(c.jxb_id)}">详情</button>
                <button class="btn btn-xs btn-ghost-danger btn-pool-del" data-jxb="${esc(c.jxb_id)}">删除</button>
              </div>
            </div>
          </div>
        `;
      })
      .join('');
  }

  function renderRound2() {
    const box = document.getElementById('round2-list');
    if (appState.mode !== 'round2') return;
    if (!appState.courses.length) {
      box.innerHTML = `<div class="empty-state">暂无预导入课程，导入后可在此对比实时剩余名额。</div>`;
      return;
    }

    const sorted = [...appState.courses].sort((a, b) => {
      const remA = (a.capacity || 0) - (a.breakdown ? a.breakdown.total_real : a.ref_enrolled || 0);
      const remB = (b.capacity || 0) - (b.breakdown ? b.breakdown.total_real : b.ref_enrolled || 0);
      return remB - remA;
    });

    box.innerHTML = sorted
      .map((c) => {
        const cur = c.breakdown ? c.breakdown.total_real : c.ref_enrolled || 0;
        const rem = (c.capacity || 0) - cur;
        const tagCls = rem > 0 ? 'good' : 'low';
        return `
          <div class="pool-card desire-${esc(c.desire)}">
            <div class="pool-head">
              <div>
                <div class="pool-title">${esc(c.jxbmc)}</div>
                <div class="muted">${esc(c.kch_id)} · ${esc(c.teacher)} · ${esc(c.campus)}</div>
              </div>
              <span class="metric-tag ${tagCls}">${rem > 0 ? `余 ${rem}` : `超容 ${Math.abs(rem)}`}</span>
            </div>
            <div class="pool-meta">
              <div>🕒 ${esc((c.schedule_text || '').replace(/\n/g, ' / '))}</div>
              <div>人数：${cur} / ${c.capacity} ${c.breakdown ? '（实时统计）' : '（列表参考）'}</div>
            </div>
          </div>
        `;
      })
      .join('');
  }

  // -------------------------
  // Course Detail Modal
  // -------------------------
  function openCourseDetail(jxbId) {
    const c = appState.courses.find((x) => x.jxb_id === jxbId);
    if (!c) return;
    appState.detailJxbId = jxbId;

    const pr = c.probability;
    const bd = c.breakdown;
    document.getElementById('detail-title').textContent = `${c.jxbmc} (${c.kch_id})`;

    const tiersHtml = bd
      ? `<div class="tier-grid">
          <div class="tier-item ${bd.my_tier.includes('预置') ? 'mine' : ''}"><span>预置已选人数</span><b>${bd.preset_count}</b></div>
          <div class="tier-item ${bd.my_tier.includes('培养方案') ? 'mine' : ''}"><span>培养方案已选人数</span><b>${bd.plan_count}</b></div>
          <div class="tier-item ${bd.my_tier.includes('高年级') ? 'mine' : ''}"><span>高年级已选人数</span><b>${bd.senior_count}</b></div>
          <div class="tier-item ${bd.my_tier.includes('其他') ? 'mine' : ''}"><span>其他已选人数</span><b>${bd.other_count}</b></div>
        </div>
        <div class="muted" style="margin-top:6px">实时总计：<b>${bd.total_real}</b> / 总名额 <b>${c.capacity}</b> ${bd.my_tier ? `· 本人档位 ★${esc(bd.my_tier)}` : ''}</div>`
      : `<div class="muted">尚未采集该教学班的人数明细，请点击顶部“↻ 刷新明细”。</div>`;

    const conflictHtml = (c.conflicts || []).length
      ? c.conflicts
          .map(
            (cf) =>
              `<div class="diff-item drop">${esc(cf.jxbmc)} (${esc(cf.kch_id)}) — ${cf.reasons
                .map((r) => (r === 'same_course' ? '课程号相同' : '时间重叠'))
                .join(' + ')}</div>`
          )
          .join('')
      : `<div class="muted">与当前课表中其他预导入课程无冲突。</div>`;

    document.getElementById('detail-body').innerHTML = `
      <div class="detail-kv">
        <div class="detail-k">课程名称</div><div>${esc(c.kcmc)}（${c.credits} 学分）</div>
        <div class="detail-k">教师 / 校区</div><div>${esc(c.teacher)} ${esc(c.teacher_title)} ${c.teacher_id ? `(${esc(c.teacher_id)})` : ''} · ${esc(c.campus)}</div>
        <div class="detail-k">上课时间</div><div>${esc((c.schedule_text || '').replace(/\n/g, ' / '))}</div>
        <div class="detail-k">开课学院</div><div>${esc(c.college || '-')}</div>
        <div class="detail-k">选课备注</div><div>${esc(c.remark || '-')}</div>
        <div class="detail-k">想要程度</div>
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
          <select id="detail-desire-sel" class="select">
            <option value="must" ${c.desire === 'must' ? 'selected' : ''}>★ 特别想要</option>
            <option value="normal" ${c.desire === 'normal' ? 'selected' : ''}>一般（默认）</option>
            <option value="optional" ${c.desire === 'optional' ? 'selected' : ''}>可灵活丢弃</option>
          </select>
          <label class="checkbox-inline"><input id="detail-sync-kch" type="checkbox" /> 同步同课程号所有班</label>
        </div>
      </div>

      <div class="breakdown-box">
        <div style="display:flex;justify-content:space-between;align-items:center">
          <b>实时人数明细与选上概率</b>
          <span class="mini-pill ${pBadgeClass(pr?.p)}" style="font-size:12px;padding:2px 8px">${pText(pr)}</span>
        </div>
        <div class="muted" style="margin-top:4px;font-family:monospace">${esc(pr?.formula_text || '')}</div>
        ${pr?.note ? `<div class="muted" style="margin-top:2px">${esc(pr.note)}</div>` : ''}
        ${tiersHtml}
      </div>

      <div>
        <h4 style="margin:10px 0 6px;font-size:12.5px">重叠/冲突课程（含同课程号）</h4>
        ${conflictHtml}
      </div>
    `;

    document.getElementById('detail-desire-sel').addEventListener('change', async (ev) => {
      const sync = document.getElementById('detail-sync-kch').checked;
      const res = await api().update_desire(jxbId, ev.target.value, sync);
      applyAppState(res.state);
      toast('已更新想要程度', 'ok');
    });

    openModal('modal-detail');
  }

  // -------------------------
  // Import Modal Logic
  // -------------------------
  function renderImportCandidates(containerId, list, checkPrefix) {
    const box = document.getElementById(containerId);
    if (!list.length) {
      box.innerHTML = `<div class="empty-state">暂无可导入的教学班数据。</div>`;
      updateImportSelectedCount();
      return;
    }

    const existingIds = new Set(appState.courses.map((c) => c.jxb_id));
    box.innerHTML = `
      <table class="imp-table">
        <thead>
          <tr>
            <th style="width:30px"></th>
            <th>教学班 / 课程号</th>
            <th>教师</th>
            <th>上课时间 / 校区</th>
            <th>实时人数明细</th>
            <th>概率 p</th>
            <th>想要程度</th>
          </tr>
        </thead>
        <tbody>
          ${list
            .map((c, idx) => {
              const pr = c.probability;
              const bd = c.breakdown;
              const already = existingIds.has(c.jxb_id);
              const bdTxt = bd
                ? `实${bd.total_real}/${c.capacity}<br/><span class="muted">预${bd.preset_count} 培${bd.plan_count} 高${bd.senior_count} 其${bd.other_count}</span>`
                : `参考 ${c.ref_enrolled}/${c.capacity}`;
              return `
                <tr>
                  <td><input type="checkbox" class="${checkPrefix}-chk" data-idx="${idx}" /></td>
                  <td>
                    <div style="font-weight:700">${esc(c.jxbmc)} ${already ? '<span class="mini-pill mini-p-high">已在课表</span>' : ''}</div>
                    <div class="muted">${esc(c.kch_id)} · ${c.credits} 学分</div>
                  </td>
                  <td>${esc(c.teacher)}<div class="muted">${esc(c.teacher_title)}</div></td>
                  <td>${esc((c.schedule_text || '').replace(/\n/g, ' / '))}<div class="muted">${esc(c.campus)}</div></td>
                  <td>${bdTxt}</td>
                  <td><span class="mini-pill ${pBadgeClass(pr?.p)}">${pText(pr)}</span></td>
                  <td>
                    <select class="select ${checkPrefix}-desire" data-idx="${idx}" style="padding:3px 6px">
                      <option value="must">特别想要</option>
                      <option value="normal" selected>一般</option>
                      <option value="optional">可灵活丢弃</option>
                    </select>
                  </td>
                </tr>
              `;
            })
            .join('')}
        </tbody>
      </table>
    `;
    updateImportSelectedCount();
  }

  function activeImportTab() {
    const btn = document.querySelector('#modal-import .mtab-btn.active');
    return btn ? btn.dataset.mtab : 'live-search';
  }

  function updateImportSelectedCount() {
    const tab = activeImportTab();
    const footer = document.getElementById('import-modal-footer');
    if (tab === 'manual') {
      footer.classList.add('hidden');
      return;
    }
    footer.classList.remove('hidden');
    const prefix = tab === 'live-search' ? 'live' : 'scan';
    const count = document.querySelectorAll(`.${prefix}-chk:checked`).length;
    document.getElementById('import-selected-count').textContent = `已勾选 ${count} 个教学班`;
  }

  // -------------------------
  // One-Click Arrangement Apply (High Availability)
  // -------------------------
  async function openApplyPreview(rank) {
    const arr = appState.arrangements.find((a) => a.rank === rank);
    if (!arr) return;
    appState.pendingApplyJxbIds = arr.jxb_ids;

    document.getElementById('apply-title').textContent = `🚀 一键选取排列 #${arr.rank}（高可用串行模式）`;
    document.getElementById('apply-body').innerHTML = `<div class="empty-state">正在读取教务系统当前真实已选课表并计算退/选差异...</div>`;
    document.getElementById('btn-confirm-apply').disabled = true;
    document.getElementById('apply-footer').classList.remove('hidden');
    openModal('modal-apply');

    try {
      const res = await api().preview_apply_arrangement(arr.jxb_ids);
      if (!res.ok) {
        document.getElementById('apply-body').innerHTML = `<div class="alert-box alert-danger">无法生成执行计划：${esc(res.error)}</div>`;
        return;
      }
      const plan = res.plan;
      let html = '';
      if (plan.has_preset_drop) {
        html += `<div class="alert-box alert-danger">⚠️ <b>重要提醒：</b>将退选的课程中包含<strong>系统预置/系统调整</strong>课程！退选后可能失去预置优先级，请务必确认后再执行。</div>`;
      } else {
        html += `<div class="alert-box alert-info">系统将先按串行安全间隔自动退选冲突/同课号课程，随后刷新教学班参数并按「特别想要」优先顺序依次选课。</div>`;
      }

      html += `<div class="diff-section"><h4>🟢 保持不变（已选且教学班一致：${plan.keep.length} 门）</h4>`;
      html += plan.keep.length
        ? plan.keep.map((k) => `<div class="diff-item keep">${esc(k.jxbmc)} (${esc(k.kch_id)}) · ${esc(k.teacher)}</div>`).join('')
        : `<div class="muted">无</div>`;
      html += `</div>`;

      html += `<div class="diff-section"><h4>🔴 将自动退选（重复课程号 / 时间重叠：${plan.to_drop.length} 门）</h4>`;
      html += plan.to_drop.length
        ? plan.to_drop
            .map(
              (d) =>
                `<div class="diff-item drop">
                  <b>${esc(d.jxbmc)}</b> (${esc(d.kch_id)}) ${d.is_preset ? '<span class="mini-pill mini-conflict">已预置</span>' : ''}
                  <div class="muted">原因：${esc((d.reasons || []).join('；'))}</div>
                </div>`
            )
            .join('')
        : `<div class="muted">无需退选任何课程</div>`;
      html += `</div>`;

      html += `<div class="diff-section"><h4>🔵 将自动选入（${plan.to_enroll.length} 门）</h4>`;
      html += plan.to_enroll.length
        ? plan.to_enroll
            .map(
              (e) =>
                `<div class="diff-item enroll">
                  <span class="desire-pill ${esc(e.desire)}">${esc(desireLabel(e.desire))}</span>
                  <b>${esc(e.jxbmc)}</b> (${esc(e.kch_id)}) · ${esc(e.teacher)}
                  <span class="mini-pill ${pBadgeClass(e.probability?.p)}">${pText(e.probability)}</span>
                </div>`
            )
            .join('')
        : `<div class="muted">目标排列中的课程均已选上，无需重复选课。</div>`;
      html += `</div>`;

      document.getElementById('apply-body').innerHTML = html;
      document.getElementById('btn-confirm-apply').disabled = plan.to_drop.length === 0 && plan.to_enroll.length === 0;
    } catch (err) {
      document.getElementById('apply-body').innerHTML = `<div class="alert-box alert-danger">加载失败：${esc(err.message)}</div>`;
    }
  }

  async function runApplyExecution() {
    if (!appState.pendingApplyJxbIds) return;
    const delayMs = Math.max(600, parseInt(document.getElementById('apply-delay').value || '1000', 10));
    const btn = document.getElementById('btn-confirm-apply');
    btn.disabled = true;
    document.getElementById('apply-body').innerHTML = `<div class="empty-state">⏳ 正在串行执行退课与选课（步间间隔 ${delayMs}ms，含自动重试），请勿关闭教务窗口...</div>`;

    try {
      const res = await api().execute_apply_arrangement(appState.pendingApplyJxbIds, delayMs);
      if (res.error && !(res.logs || []).length) {
        document.getElementById('apply-body').innerHTML = `<div class="alert-box alert-danger">执行中断：${esc(res.error)}</div>`;
        return;
      }
      const logsHtml = (res.logs || [])
        .map(
          (l) =>
            `<div class="diff-item ${l.ok ? 'keep' : 'drop'}">
              <b>${l.phase === 'drop' ? '退课' : '选课'}</b> · ${esc(l.name)} (${esc(l.kch_id)}) —
              <b>${l.ok ? '✅ 成功' : '❌ 失败'}</b>
              ${l.msg ? `<div class="muted">${esc(l.msg)}</div>` : ''}
            </div>`
        )
        .join('');
      const summaryCls = res.ok ? 'alert-info' : 'alert-danger';
      document.getElementById('apply-body').innerHTML = `
        <div class="alert-box ${summaryCls}">
          执行完成：保持 ${res.kept_total || 0} 门 · 退课 ${(res.drop_total || 0) - (res.drop_failures || 0)}/${res.drop_total || 0} 成功 · 选课 ${(res.enroll_total || 0) - (res.enroll_failures || 0)}/${res.enroll_total || 0} 成功。已自动刷新教务页面。
        </div>
        ${logsHtml || '<div class="muted">无变更操作。</div>'}
      `;
      toast(res.ok ? '排列一键选取全部成功！' : '执行完成，部分条目失败请查看详情', res.ok ? 'ok' : 'warn');
    } catch (err) {
      document.getElementById('apply-body').innerHTML = `<div class="alert-box alert-danger">执行异常：${esc(err.message)}</div>`;
    }
  }

  // -------------------------
  // Modal Utilities & Events
  // -------------------------
  function openModal(id) {
    document.getElementById(id).classList.remove('hidden');
  }
  function closeModal(id) {
    document.getElementById(id).classList.add('hidden');
  }

  function bindEvents() {
    // Close modals
    document.querySelectorAll('[data-close]').forEach((btn) => {
      btn.addEventListener('click', () => closeModal(btn.dataset.close));
    });
    document.querySelectorAll('.modal-backdrop').forEach((bg) => {
      bg.addEventListener('click', (e) => {
        if (e.target === bg) closeModal(bg.id);
      });
    });

    // Mode switch
    document.querySelectorAll('.mode-btn').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const st = await api().set_mode(btn.dataset.mode);
        applyAppState(st);
        toast(btn.dataset.mode === 'round2' ? '已切换至二轮选课模式（不生成排列建议）' : '已切换至一轮选课模式', 'ok');
      });
    });

    // Sidebar tabs
    document.querySelectorAll('#sidebar-tabs .tab-btn').forEach((btn) => {
      btn.addEventListener('click', () => switchSidebarTab(btn.dataset.tab));
    });

    // Topbar actions
    document.getElementById('portal-status-pill').addEventListener('click', () => refreshPortalStatus(false));
    document.getElementById('btn-toggle-portal').addEventListener('click', async () => {
      const res = await api().toggle_portal_window();
      if (res.ok) {
        appState.portalVisible = Boolean(res.portal_visible);
        renderPortalButton();
      } else {
        toast(res.error || '切换教务窗口失败', 'err');
      }
    });

    document.getElementById('btn-refresh-bd').addEventListener('click', async () => {
      const btn = document.getElementById('btn-refresh-bd');
      btn.disabled = true;
      btn.textContent = '↻ 采集中...';
      try {
        const res = await api().refresh_pool_breakdowns(380);
        if (res.ok) {
          applyAppState(res.state);
          toast(`已刷新 ${res.updated} 个教学班明细` + (res.failed.length ? `（${res.failed.length} 失败）` : ''), res.failed.length ? 'warn' : 'ok');
        } else {
          toast(res.error || '刷新失败', 'err');
        }
      } finally {
        btn.disabled = false;
        btn.textContent = '↻ 刷新明细';
      }
    });

    document.getElementById('btn-open-import').addEventListener('click', () => {
      openModal('modal-import');
      updateImportSelectedCount();
    });

    document.getElementById('btn-exit-preview').addEventListener('click', () => {
      appState.previewRank = null;
      renderTimetable();
      renderArrangements();
    });

    document.getElementById('btn-load-demo').addEventListener('click', async () => {
      const res = await api().load_demo_data();
      applyAppState(res.state);
      toast('已载入上海大学风格示例课程（含重叠与同课号候选）', 'ok');
    });

    document.getElementById('btn-clear-all').addEventListener('click', async () => {
      if (!appState.courses.length) return;
      if (!confirm(`确定清空全部 ${appState.courses.length} 个预导入教学班吗？（不会影响教务实际已选课）`)) return;
      const res = await api().clear_courses();
      appState.previewRank = null;
      applyAppState(res.state);
      toast('已清空预导入课表', 'ok');
    });

    // Timetable card click -> detail modal
    document.getElementById('timetable-grid').addEventListener('click', (e) => {
      const card = e.target.closest('.tt-card');
      if (card) openCourseDetail(card.dataset.jxb);
    });

    // Arrangement actions
    document.getElementById('arrangements-list').addEventListener('click', (e) => {
      const pv = e.target.closest('.btn-arr-preview');
      if (pv) {
        const r = Number(pv.dataset.rank);
        appState.previewRank = appState.previewRank === r ? null : r;
        renderTimetable();
        renderArrangements();
        return;
      }
      const ap = e.target.closest('.btn-arr-apply');
      if (ap) {
        openApplyPreview(Number(ap.dataset.rank));
      }
    });

    // Pool filter & actions
    document.getElementById('pool-search').addEventListener('input', renderPool);
    document.getElementById('pool-desire-filter').addEventListener('change', renderPool);

    document.getElementById('pool-list').addEventListener('change', async (e) => {
      const sel = e.target.closest('.pool-desire-sel');
      if (sel) {
        const res = await api().update_desire(sel.dataset.jxb, sel.value, false);
        applyAppState(res.state);
        toast('已更新想要程度', 'ok');
      }
    });
    document.getElementById('pool-list').addEventListener('click', async (e) => {
      const dBtn = e.target.closest('.btn-pool-detail');
      if (dBtn) {
        openCourseDetail(dBtn.dataset.jxb);
        return;
      }
      const delBtn = e.target.closest('.btn-pool-del');
      if (delBtn) {
        const res = await api().delete_course(delBtn.dataset.jxb);
        applyAppState(res.state);
        toast('已从课表移除', 'ok');
      }
    });

    // Detail modal delete
    document.getElementById('btn-detail-delete').addEventListener('click', async () => {
      if (!appState.detailJxbId) return;
      const res = await api().delete_course(appState.detailJxbId);
      closeModal('modal-detail');
      applyAppState(res.state);
      toast('已移除课程', 'ok');
    });

    // Import modal sub-tabs
    document.querySelectorAll('#modal-import .mtab-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        document.querySelectorAll('#modal-import .mtab-btn').forEach((b) => b.classList.remove('active'));
        btn.classList.add('active');
        document.querySelectorAll('#modal-import .mtab-pane').forEach((p) => p.classList.remove('active'));
        document.getElementById(`mtab-${btn.dataset.mtab}`).classList.add('active');
        updateImportSelectedCount();
      });
    });

    // Live Search
    document.getElementById('btn-do-live-search').addEventListener('click', async () => {
      const kw = (document.getElementById('imp-search-kw').value || '').trim();
      const fetchBd = document.getElementById('imp-fetch-bd').checked;
      const delayMs = parseInt(document.getElementById('imp-delay').value || '350', 10);
      const statusEl = document.getElementById('imp-search-status');
      const btn = document.getElementById('btn-do-live-search');
      btn.disabled = true;
      statusEl.textContent = '正在向教务系统查询课程并爬取实时明细...';
      try {
        const res = await api().search_live_courses(kw, fetchBd, delayMs);
        if (!res.ok) {
          statusEl.textContent = '查询失败：' + res.error;
          toast(res.error, 'err');
          return;
        }
        appState.liveCandidates = res.candidates || [];
        statusEl.textContent = `找到 ${appState.liveCandidates.length} 个教学班（勾选后点右下角导入）。`;
        renderImportCandidates('imp-live-results', appState.liveCandidates, 'live');
      } finally {
        btn.disabled = false;
      }
    });

    // Page Scan
    document.getElementById('btn-do-page-scan').addEventListener('click', async () => {
      const fetchBd = document.getElementById('scan-fetch-bd').checked;
      const statusEl = document.getElementById('scan-status');
      const btn = document.getElementById('btn-do-page-scan');
      btn.disabled = true;
      statusEl.textContent = '正在扫描教务窗口中已展开的教学班...';
      try {
        const res = await api().scan_portal_page(fetchBd, 350);
        if (!res.ok) {
          statusEl.textContent = '扫描失败：' + res.error;
          toast(res.error, 'err');
          return;
        }
        appState.scanCandidates = res.candidates || [];
        statusEl.textContent = `扫描到 ${appState.scanCandidates.length} 个教学班。`;
        renderImportCandidates('imp-scan-results', appState.scanCandidates, 'scan');
      } finally {
        btn.disabled = false;
      }
    });

    // Import already selected from SHU
    document.getElementById('btn-scan-selected').addEventListener('click', async () => {
      const statusEl = document.getElementById('scan-status');
      statusEl.textContent = '正在读取教务当前已选课程...';
      const res = await api().fetch_live_selected();
      if (!res.ok) {
        statusEl.textContent = '读取失败：' + res.error;
        toast(res.error, 'err');
        return;
      }
      const list = (res.selected || []).map((s) => ({
        ...s,
        source: 'page_scan',
        probability: { p: null, p_percent: null },
      }));
      appState.scanCandidates = list;
      statusEl.textContent = `读取到 ${list.length} 门当前教务已选课程（勾选后导入）。`;
      renderImportCandidates('imp-scan-results', appState.scanCandidates, 'scan');
    });

    // Check-all & batch desire for import tables
    ['imp', 'scan'].forEach((idPrefix) => {
      const clsPrefix = idPrefix === 'imp' ? 'live' : 'scan';
      document.getElementById(`${idPrefix}-check-all`).addEventListener('change', (e) => {
        document.querySelectorAll(`.${clsPrefix}-chk`).forEach((c) => (c.checked = e.target.checked));
        updateImportSelectedCount();
      });
      document.getElementById(`${idPrefix}-batch-desire`).addEventListener('change', (e) => {
        document.querySelectorAll(`.${clsPrefix}-desire`).forEach((s) => (s.value = e.target.value));
      });
    });

    document.getElementById('modal-import').addEventListener('change', (e) => {
      if (e.target.matches('.live-chk, .scan-chk')) updateImportSelectedCount();
    });

    // Confirm batch import
    document.getElementById('btn-confirm-import').addEventListener('click', async () => {
      const tab = activeImportTab();
      const prefix = tab === 'live-search' ? 'live' : 'scan';
      const sourceList = tab === 'live-search' ? appState.liveCandidates : appState.scanCandidates;
      const checked = document.querySelectorAll(`.${prefix}-chk:checked`);
      if (!checked.length) {
        toast('请先勾选至少一个教学班', 'warn');
        return;
      }
      const toImport = [];
      checked.forEach((chk) => {
        const idx = Number(chk.dataset.idx);
        const item = sourceList[idx];
        const desireSel = document.querySelector(`.${prefix}-desire[data-idx="${idx}"]`);
        if (item) {
          toImport.push({
            ...item,
            desire: desireSel ? desireSel.value : 'normal',
          });
        }
      });
      const res = await api().import_courses(toImport);
      applyAppState(res.state);
      closeModal('modal-import');
      toast(`已成功导入 ${res.imported} 个教学班（仅预导入课表）`, 'ok');
    });

    // Manual add
    document.getElementById('btn-manual-add').addEventListener('click', async () => {
      const kch_id = document.getElementById('man-kch').value.trim();
      const kcmc = document.getElementById('man-kcmc').value.trim();
      const schedule_text = document.getElementById('man-schedule').value.trim();
      if (!kch_id || !kcmc || !schedule_text) {
        toast('请填写课程号、课程名称和上课时间', 'warn');
        return;
      }
      const cap = parseInt(document.getElementById('man-cap').value || '0', 10) || 0;
      const preset = parseInt(document.getElementById('man-preset').value || '0', 10) || 0;
      const senior = parseInt(document.getElementById('man-senior').value || '0', 10) || 0;
      const plan = parseInt(document.getElementById('man-plan').value || '0', 10) || 0;

      const item = {
        kch_id,
        kcmc,
        jxbmc: document.getElementById('man-jxbmc').value.trim() || `${kcmc}-手动`,
        teacher: document.getElementById('man-teacher').value.trim(),
        campus: document.getElementById('man-campus').value.trim(),
        credits: parseFloat(document.getElementById('man-credits').value || '0') || 0,
        schedule_text,
        capacity: cap,
        ref_enrolled: preset + senior + plan,
        desire: document.getElementById('man-desire').value,
        breakdown: {
          preset_count: preset,
          senior_count: senior,
          plan_count: plan,
          other_count: 0,
          total_real: preset + senior + plan,
          my_tier: '培养方案已选人数',
          tiers: [
            { label: '预置已选人数', count: preset, is_mine: false },
            { label: '培养方案已选人数', count: plan, is_mine: true },
            { label: '高年级已选人数', count: senior, is_mine: false },
            { label: '其他已选人数', count: 0, is_mine: false },
          ],
          fetched_at: new Date().toISOString(),
        },
        source: 'manual',
      };

      const res = await api().import_courses([item]);
      applyAppState(res.state);
      closeModal('modal-import');
      toast(`已导入 ${item.jxbmc}`, 'ok');
    });

    // Apply confirmation
    document.getElementById('btn-confirm-apply').addEventListener('click', runApplyExecution);
  }

  // -------------------------
  // Bootstrap
  // -------------------------
  async function init() {
    bindEvents();
    try {
      const st = await api().get_app_state();
      applyAppState(st);
      await refreshPortalStatus(true);
    } catch (err) {
      toast('初始化失败：' + err.message, 'err');
    }
    setInterval(() => refreshPortalStatus(true), 5000);
  }

  if (window.pywebview && window.pywebview.api) {
    init();
  } else {
    window.addEventListener('pywebviewready', init);
  }
})();
