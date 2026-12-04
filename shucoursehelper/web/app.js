(() => {
  'use strict';

  const DAYS = ['星期一', '星期二', '星期三', '星期四', '星期五', '星期六', '星期日'];
  const PROBABILITY_TIER_LABELS = { plan: '培养方案', senior: '高年级', preset: '预制' };
  const supportsPopover = 'popover' in HTMLElement.prototype;

  const appState = {
    mode: 'round1', // round1 | round2
    courses: [],
    arrangements: [],
    arrangementStrategy: null,
    stableProbabilityPercent: null,
    previewRank: null, // null = show all pre-imported courses
    activeTab: 'arrangements',
    liveCandidates: [],
    scanCandidates: [],
    detailJxbId: null,
    detailTrigger: null,
    applyPreview: null,
    applying: false,
  };
  let requestedArrangementStrategy = null;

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
    const box = document.querySelector('dialog[open] .modal-toast') || document.getElementById('toast-box');
    const el = document.createElement('div');
    el.className = `toast ${type}`;
    el.textContent = msg;
    box.replaceChildren(el);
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
    const prefix = prob?.tier && prob.tier !== 'plan' ? `${PROBABILITY_TIER_LABELS[prob.tier]} ` : '';
    return prefix + (prob?.p == null ? '待采集' : `${prob.p_percent.toFixed(0)}%`);
  }

  function probabilityTierOptions(prefix, selected = 'plan') {
    return Object.entries(PROBABILITY_TIER_LABELS).map(([tier, label]) => `
      <div>
        <input type="radio" name="${prefix}-tier" id="${prefix}-tier-${tier}" value="${tier}" ${tier === selected ? 'checked' : ''} />
        <label for="${prefix}-tier-${tier}">${label}${tier === 'preset' ? '（100%）' : ''}</label>
      </div>`
    ).join('');
  }

  // -------------------------
  // State Sync & Rendering
  // -------------------------
  function applyAppState(st, strategyChanged = false) {
    if (!st) return;
    if (!strategyChanged && appState.arrangementStrategy
        && st.arrangement_strategy !== appState.arrangementStrategy) {
      // A course or mode update can return a snapshot built before a strategy change.
      api().get_app_state().then((current) => {
        if (current.arrangement_strategy === appState.arrangementStrategy) applyAppState(current);
      }).catch((err) => toast(`无法刷新排列建议。${err.message}`, 'err'));
      return;
    }
    const preview = appState.arrangements.find((arr) => arr.rank === appState.previewRank);
    appState.mode = st.mode || 'round1';
    appState.courses = st.courses || [];
    appState.arrangements = st.arrangements || [];
    appState.arrangementStrategy = st.arrangement_strategy;
    appState.stableProbabilityPercent = st.stable_probability_percent;

    if (appState.mode === 'round2') {
      appState.previewRank = null;
      if (appState.activeTab === 'arrangements') {
        appState.activeTab = 'pool';
      }
    } else if (preview) {
      const previewIds = new Set(preview.jxb_ids);
      const matching = appState.arrangements.find((arr) => arr.jxb_ids.length === previewIds.size
        && arr.jxb_ids.every((id) => previewIds.has(id)));
      appState.previewRank = matching?.rank ?? null;
    }

    renderModeUI();
    renderTimetable();
    renderSidebar();
  }

  function renderModeUI() {
    document.querySelectorAll('.mode-btn').forEach((button) => {
      const current = button.dataset.mode === appState.mode;
      button.classList.toggle('active', current);
      button.setAttribute('aria-pressed', String(current));
    });
    const secondRound = appState.mode === 'round2';
    document.getElementById('tab-arrangements').classList.toggle('hidden', secondRound);
    document.getElementById('tab-round2').classList.toggle('hidden', !secondRound);
    document.getElementById('sidebar-description').textContent = secondRound
      ? '查看已导入教学班的名额' : '预览无冲突的课程组合';

    switchSidebarTab(appState.activeTab);
  }

  function switchSidebarTab(tab) {
    if (appState.mode === 'round2' && tab === 'arrangements') tab = 'pool';
    if (appState.mode === 'round1' && tab === 'round2') tab = 'arrangements';
    appState.activeTab = tab;

    document.querySelectorAll('#sidebar-tabs .tab-btn').forEach((b) => {
      setTabSelection(b, b.dataset.tab === tab);
    });
  }

  function setTabSelection(button, selected) {
    button.classList.toggle('active', selected);
    button.setAttribute('aria-selected', String(selected));
    button.tabIndex = selected ? 0 : -1;
    document.getElementById(button.getAttribute('aria-controls')).classList.toggle('active', selected);
  }

  async function refreshPortalStatus(silent = true) {
    try {
      const st = await api().get_portal_status();

      const pill = document.getElementById('portal-status-pill');
      const txt = document.getElementById('portal-status-text');
      if (st.ready) {
        pill.className = 'status-pill ready';
        const termStr = [st.xkxnmc, st.xkxqmc ? st.xkxqmc + '学期' : '', st.xklcmc].filter(Boolean).join(' ');
        txt.textContent = termStr ? `已就绪 · ${termStr}` : '教务选课页已就绪';
      } else if (st.connected && st.url && st.url.includes('jwxt.shu.edu.cn')) {
        pill.className = 'status-pill warn';
        txt.textContent = '请进入教务选课页';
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
  // Timetable Rendering
  // -------------------------
  function weeksOverlap(wA, wB) {
    if (!wA || !wA.length || !wB || !wB.length) return true;
    const setA = new Set(wA);
    return wB.some((w) => setA.has(w));
  }

  function groupDayEvents(events) {
    events.sort((a, b) => a.start - b.start || (b.end - b.start) - (a.end - a.start));

    // Only join intersecting period ranges. Adjacent periods remain separate.
    const clusters = [];
    let current;
    for (const ev of events) {
      if (!current || ev.start > current.end) {
        current = { start: ev.start, end: ev.end, events: [] };
        clusters.push(current);
      }
      for (const other of current.events) {
        if (other.end < ev.start || other.course.jxb_id === ev.course.jxb_id) continue;
        if (weeksOverlap(other.slot.weeks, ev.slot.weeks)) {
          other.hasRealTimeConflict = ev.hasRealTimeConflict = true;
        } else {
          other.hasSplitWeekShare = ev.hasSplitWeekShare = true;
        }
      }
      current.events.push(ev);
      current.end = Math.max(current.end, ev.end);
    }
    return clusters;
  }

  function periodLabel(start, end) {
    return `第 ${start === end ? start : `${start}–${end}`} 节`;
  }

  function renderTimetableStack(cluster, day, kchCounts) {
    const { start, end, events } = cluster;
    const id = `tt-stack-${day}-${start}`;
    const title = `${DAYS[day - 1]} · ${periodLabel(start, end)}`;
    const byClass = new Map();
    for (const event of events) {
      const jxbId = event.course.jxb_id;
      if (!byClass.has(jxbId)) byClass.set(jxbId, []);
      byClass.get(jxbId).push(event);
    }

    const count = `${byClass.size} 个教学班`;
    const overlaps = events.some((ev) => ev.hasRealTimeConflict);
    const splitWeeks = events.some((ev) => ev.hasSplitWeekShare);
    const first = events[0].course;
    const summary = first.kcmc || first.jxbmc;
    const list = [...byClass.values()].map((entries) => {
      const { course } = entries[0];
      const { probability } = course;
      const times = [...new Set(entries.map(({ start, end, slot }) =>
        [periodLabel(start, end), slot.week_label].filter(Boolean).join(' · ')))];
      return `
        <li>
          <button type="button" class="tt-stack-course" data-jxb="${esc(course.jxb_id)}">
            <span class="tt-stack-course-title">${esc(course.jxbmc || course.kcmc)}</span>
            <span class="mini-pill ${pBadgeClass(probability?.p)}">${pText(probability)}</span>
            <span class="tt-stack-course-meta">${esc(course.teacher || '未知教师')} · ${esc(times.join(' / '))}</span>
            <span class="tt-stack-course-tags">
              <span class="desire-pill ${esc(course.desire)}">${desireLabel(course.desire)}</span>
              ${entries.some((ev) => ev.hasRealTimeConflict) ? '<span class="mini-pill mini-conflict">重叠</span>' : ''}
              ${entries.some((ev) => ev.hasSplitWeekShare) ? '<span class="mini-pill mini-split">错周</span>' : ''}
              ${kchCounts.get(course.kch_id) > 1 ? '<span class="mini-pill mini-same">同课号</span>' : ''}
            </span>
          </button>
        </li>`;
    }).join('');

    return `
      <button type="button" id="${id}-trigger"
              class="tt-card tt-stack${start === end ? ' is-short' : ''}${overlaps ? ' is-time-conflict' : ''}"
              style="--start:${start - 1};--span:${end - start + 1};"
              ${supportsPopover ? `popovertarget="${id}"` : ''} aria-controls="${id}" aria-haspopup="dialog"
              aria-label="${title}，${count}${overlaps ? '，时间重叠' : ''}${splitWeeks ? '，含错周' : ''}">
        <span class="tt-stack-heading">
          ${count}<span class="tt-stack-icon" aria-hidden="true"></span>
        </span>
        <span class="tt-card-title tt-stack-summary">${esc(summary)}${byClass.size > 1 ? ' 等' : ''}</span>
        <span class="tt-stack-caption">${overlaps ? '时间重叠' : splitWeeks ? '错周上课' : '查看上课安排'}</span>
      </button>
      <dialog id="${id}" class="tt-stack-panel" ${supportsPopover ? 'popover="auto"' : ''} aria-labelledby="${id}-title">
        <div class="tt-stack-panel-heading">
          <div>
            <h3 id="${id}-title">${title}</h3>
            <p>${count}</p>
          </div>
          <button type="button" class="icon-btn tt-stack-close" aria-label="关闭教学班列表"
                  ${supportsPopover ? `popovertarget="${id}" popovertargetaction="hide"` : ''}>×</button>
        </div>
        <ul class="tt-stack-list">${list}</ul>
      </dialog>`;
  }

  function renderTimetable() {
    const grid = document.getElementById('timetable-grid');
    const active = document.activeElement;
    const activePanel = active?.closest('.tt-stack-panel');
    const activeStack = active?.closest('.tt-stack');
    const viewBadge = document.getElementById('view-indicator');
    const exitBtn = document.getElementById('btn-exit-preview');

    const preview = appState.arrangements.find((arr) => arr.rank === appState.previewRank);
    const visibleCourses = preview
      ? appState.courses.filter((course) => preview.jxb_ids.includes(course.jxb_id)) : appState.courses;
    viewBadge.textContent = preview
      ? `预览排列 #${preview.rank} · ${preview.total_count} 门 · ${preview.total_credits} 学分 · 联合概率 ${preview.joint_percent}%`
      : appState.mode === 'round2' ? '二轮 · 全部预导入课程' : '全部预导入课程';
    viewBadge.classList.toggle('previewing', Boolean(preview));
    exitBtn.classList.toggle('hidden', !preview);
    document.getElementById('btn-clear-all').disabled = !appState.courses.length;

    const kchCounts = new Map();
    for (const c of visibleCourses) {
      if (c.kch_id) kchCounts.set(c.kch_id, (kchCounts.get(c.kch_id) || 0) + 1);
    }
    const timeConflictCourses = appState.courses.filter((c) =>
      (c.conflicts || []).some((cf) => cf.reasons.includes('time_overlap'))
    ).length;
    document.getElementById('stat-classes').textContent = appState.courses.length;
    document.getElementById('stat-courses').textContent = new Set(appState.courses.map((c) => c.kch_id).filter(Boolean)).size;
    const statConflicts = document.getElementById('stat-conflicts');
    statConflicts.textContent = timeConflictCourses;
    statConflicts.classList.toggle('has-conflicts', timeConflictCourses > 0);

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
          hasRealTimeConflict: false,
          hasSplitWeekShare: false,
        });
      }
    }

    const hasScheduledClasses = Object.values(dayEvents).some((events) => events.length);
    document.getElementById('timetable-empty').classList.toggle('hidden', hasScheduledClasses);
    document.getElementById('timetable-empty-text').textContent = visibleCourses.length
      ? '当前课程没有可显示的上课时间。' : '导入课程后，可在这里预览每周安排。';
    document.getElementById('btn-empty-import').classList.toggle('hidden', visibleCourses.length > 0);

    let html = `<div class="tt-corner">节次</div>`;
    for (let d = 0; d < 7; d++) {
      html += `<div class="tt-day-head${d >= 5 ? ' is-weekend' : ''}">${DAYS[d]}</div>`;
    }

    // Period labels column
    html += `<div class="tt-time-col">`;
    for (let p = 1; p <= 13; p++) {
      html += `<div class="tt-period-label">${p}</div>`;
    }
    html += `</div>`;

    // 7 Day columns
    for (let d = 1; d <= 7; d++) {
      const clusters = groupDayEvents(dayEvents[d]);
      html += `<div class="tt-day-col${d >= 6 ? ' is-weekend' : ''}">`;
      for (const cluster of clusters) {
        if (cluster.events.length > 1) {
          html += renderTimetableStack(cluster, d, kchCounts);
          continue;
        }
        const [ev] = cluster.events;
        const c = ev.course;
        const periodSpan = ev.end - ev.start + 1;
        const isSameKch = c.kch_id && kchCounts.get(c.kch_id) > 1;
        const prob = c.probability;

        const cls = [
          'tt-card',
          `desire-${esc(c.desire || 'normal')}`,
          periodSpan === 1 ? 'is-short' : '',
          isSameKch ? 'is-same-kch' : '',
        ]
          .filter(Boolean)
          .join(' ');

        const badges = [];
        badges.push(`<span class="mini-pill ${pBadgeClass(prob?.p)}" title="选上概率">${pText(prob)}</span>`);
        if (isSameKch) {
          badges.push('<span class="mini-pill mini-same" title="同课号候选">同课号</span>');
        }

        const suffixMatch = (c.jxbmc || '').match(/-\d+$/);
        const suffix = suffixMatch ? suffixMatch[0] : '';

        html += `
          <button type="button" class="${cls}"
               data-jxb="${esc(c.jxb_id)}"
               style="--start:${ev.start - 1};--span:${periodSpan};"
               aria-label="${esc(c.jxbmc)}，${esc(c.teacher || '未知教师')}，${esc(ev.slot.raw)}，${esc(desireLabel(c.desire))}${isSameKch ? '，同课号候选' : ''}，选上概率${pText(prob)}"
               title="${esc(c.jxbmc)} | ${esc(c.teacher)} | ${esc(ev.slot.raw)}">
            <span class="tt-card-title">${c.desire === 'must' ? '★ ' : ''}${esc(c.kcmc || c.jxbmc)}${esc(suffix)}</span>
            <span class="tt-card-meta">${esc(c.teacher || '未知教师')} · ${esc(ev.slot.week_label || '')}</span>
            <span class="tt-card-meta">${esc(c.campus || '')} ${c.breakdown ? `实${c.breakdown.total_real}/${c.capacity}` : `${c.ref_enrolled}/${c.capacity}`}</span>
            <span class="tt-card-badges">${badges.join('')}</span>
          </button>
        `;
      }
      html += `</div>`;
    }

    grid.innerHTML = html;
    const stackId = activePanel ? `${activePanel.id}-trigger` : activeStack?.id;
    if (stackId) (document.getElementById(stackId) || grid.parentElement).focus({ preventScroll: true });
  }

  // -------------------------
  // Sidebar Rendering
  // -------------------------
  function renderSidebar() {
    document.getElementById('badge-arr-count').textContent = String(appState.arrangements.length);
    document.getElementById('badge-pool-count').textContent = String(appState.courses.length);
    renderArrangementStrategy();
    renderArrangements();
    renderPool();
    renderRound2();
  }

  function renderArrangementStrategy() {
    const strategy = requestedArrangementStrategy ?? appState.arrangementStrategy ?? 'balanced';
    const hints = {
      balanced: '先比较「特别想要」的门数，再比较总门数、一般课程数和联合概率。',
      joint_probability: '优先推荐估算全部选上概率最高的方案。',
      stable_courses: `先比较单门估算概率 ≥ ${appState.stableProbabilityPercent}% 的门数，同分时比较预计选中门数。`,
    };
    document.querySelectorAll('#arrangement-strategy input').forEach((input) => {
      input.checked = input.value === strategy;
    });
    document.getElementById('arrangement-strategy-hint').textContent = hints[strategy];
  }

  async function changeArrangementStrategy(strategy) {
    const alreadyChanging = requestedArrangementStrategy !== null;
    requestedArrangementStrategy = strategy;
    renderArrangementStrategy();
    if (alreadyChanging) return;

    const list = document.getElementById('arrangements-list');
    list.inert = true;
    list.setAttribute('aria-busy', 'true');
    try {
      while (requestedArrangementStrategy !== appState.arrangementStrategy) {
        const st = await api().set_arrangement_strategy(requestedArrangementStrategy);
        applyAppState(st, true);
      }
      toast('已更新排列建议', 'ok');
    } catch (err) {
      toast(`无法切换推荐策略。${err.message}`, 'err');
    } finally {
      requestedArrangementStrategy = null;
      list.inert = false;
      list.removeAttribute('aria-busy');
      renderArrangementStrategy();
    }
  }

  function renderArrangements() {
    const box = document.getElementById('arrangements-list');
    if (appState.mode === 'round2') {
      box.innerHTML = '';
      return;
    }
    if (!appState.courses.length) {
      box.innerHTML = `<div class="empty-state"><span class="plan-icon" aria-hidden="true"><i></i><i></i><i></i></span><strong>暂无排列建议</strong>导入课程后自动生成选课方案。</div>`;
      return;
    }
    if (!appState.arrangements.length) {
      box.innerHTML = `<div class="empty-state">未能生成有效排列，请检查课程时间格式。</div>`;
      return;
    }

    const stableStrategy = appState.arrangementStrategy === 'stable_courses';
    box.innerHTML = appState.arrangements
      .map((arr) => {
        const isPreview = appState.previewRank === arr.rank;
        const pCls = arr.joint_probability >= 0.6 ? 'good' : arr.joint_probability >= 0.25 ? 'mid' : 'low';
        const jointMetric = `<span class="metric-tag ${pCls}" title="所有课程联合选上概率 Π(p)">联合概率 ${arr.joint_percent.toFixed(1)}%</span>`;
        const headlineMetric = stableStrategy
          ? `<span class="metric-tag good">≥ ${appState.stableProbabilityPercent}% · ${arr.stable_count} 门</span>`
          : jointMetric;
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
              ${headlineMetric}
            </div>
            <div class="arr-metrics">
              <span class="metric-tag">★特别想要 ${arr.must_count}</span>
              <span class="metric-tag">一般 ${arr.normal_count}</span>
              ${arr.optional_count ? `<span class="metric-tag">可丢弃 ${arr.optional_count}</span>` : ''}
              ${stableStrategy
                ? `${jointMetric}<span class="metric-tag" title="方案内各门课估算概率之和">预计选中 ${arr.expected_courses.toFixed(2)} 门</span>`
                : `<span class="metric-tag" title="排列内课程平均概率">均概率 ${arr.avg_percent.toFixed(1)}%</span>`}
              ${arr.has_unfetched ? `<span class="metric-tag mid">含未采集明细</span>` : ''}
            </div>
            <div class="arr-courses">${rowsHtml}</div>
            <div class="arr-actions">
              <button class="btn btn-xs btn-secondary btn-arr-preview" data-rank="${arr.rank}" aria-pressed="${isPreview}">
                ${isPreview ? '正在预览' : '预览课表'}
              </button>
              <button class="btn btn-xs btn-primary btn-arr-apply" data-rank="${arr.rank}">
                一键选取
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
        appState.courses.length ? '没有匹配的课程。' : '尚未导入课程。'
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
              <div>${esc((c.schedule_text || '未解析时间').replace(/\n/g, ' / '))}</div>
              <div>${esc(bdLine)}</div>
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
              <select class="select pool-desire-sel" data-jxb="${esc(c.jxb_id)}" aria-label="${esc(c.jxbmc)}的想要程度">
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
              <span class="metric-tag ${tagCls}">${rem < 0 ? `超容 ${Math.abs(rem)}` : `余 ${rem}`}</span>
            </div>
            <div class="pool-meta">
              <div>${esc((c.schedule_text || '').replace(/\n/g, ' / '))}</div>
              <div>人数：${cur} / ${c.capacity} ${c.breakdown ? '（实时统计）' : '（列表参考）'}</div>
              ${c.probability?.tier && c.probability.tier !== 'plan' ? `<div><span class="mini-pill ${pBadgeClass(c.probability?.p)}">${pText(c.probability)}</span></div>` : ''}
            </div>
          </div>
        `;
      })
      .join('');
  }

  // -------------------------
  // Course Detail Modal
  // -------------------------
  function renderDetailProbability(c) {
    const pr = c.probability;
    const badge = document.getElementById('detail-probability');
    badge.className = `mini-pill ${pBadgeClass(pr?.p)}`;
    badge.textContent = pText(pr);
    document.getElementById('detail-formula').textContent = pr?.formula_text || '';
    document.getElementById('detail-probability-note').textContent = pr?.note || '';
  }

  function openCourseDetail(trigger, returnFocus = trigger) {
    const jxbId = trigger.dataset.jxb;
    const c = appState.courses.find((x) => x.jxb_id === jxbId);
    if (!c) return;
    appState.detailJxbId = jxbId;
    appState.detailTrigger = returnFocus;

    const bd = c.breakdown;
    document.getElementById('detail-title').textContent = `${c.jxbmc} (${c.kch_id})`;

    const tiersHtml = bd
      ? `<div class="tier-grid">
          <div class="tier-item ${bd.my_tier.includes('预置') ? 'mine' : ''}"><span>预置已选人数</span><b>${bd.preset_count}</b></div>
          <div class="tier-item ${bd.my_tier.includes('培养方案') ? 'mine' : ''}"><span>培养方案已选人数</span><b>${bd.plan_count}</b></div>
          <div class="tier-item ${bd.my_tier.includes('高年级') ? 'mine' : ''}"><span>高年级已选人数</span><b>${bd.senior_count}</b></div>
          <div class="tier-item ${bd.my_tier.includes('其他') ? 'mine' : ''}"><span>其他已选人数</span><b>${bd.other_count}</b></div>
        </div>
        <div class="muted" style="margin-top:6px">已选总计：<b>${bd.total_real}</b> / 总名额 <b>${c.capacity}</b> ${bd.my_tier ? `· 明细档位 ★${esc(bd.my_tier)}` : ''}</div>`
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
        <label class="detail-k" for="detail-desire-sel">想要程度</label>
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
          <span id="detail-probability" class="mini-pill" style="font-size:12px;padding:2px 8px"></span>
        </div>
        <fieldset id="detail-tier-picker" class="strategy-picker detail-tier-picker">
          <legend>概率估算档位</legend>
          <div class="strategy-options">${probabilityTierOptions('detail', c.probability?.tier)}</div>
        </fieldset>
        <div id="detail-formula" class="muted" style="margin-top:4px;font-family:monospace"></div>
        <div id="detail-probability-note" class="muted"></div>
        ${tiersHtml}
      </div>

      <div>
        <h2 class="detail-subheading">冲突课程（含同课号）</h2>
        ${conflictHtml}
      </div>
    `;
    renderDetailProbability(c);

    const tierPicker = document.getElementById('detail-tier-picker');
    let savedTier = c.probability?.tier ?? 'plan';
    let savingTier = false;
    tierPicker.addEventListener('change', async () => {
      if (savingTier) return;
      savingTier = true;
      try {
        let selected = tierPicker.querySelector('input:checked').value;
        while (selected !== savedTier) {
          const res = await api().update_probability_tier(jxbId, selected);
          if (!res.ok) throw new Error(res.error || '未能保存概率估算档位');
          savedTier = selected;
          applyAppState(res.state);
          const updated = res.state.courses.find((x) => x.jxb_id === jxbId);
          if (tierPicker.isConnected && updated) renderDetailProbability(updated);
          selected = tierPicker.querySelector('input:checked').value;
        }
        toast(`概率估算档位已设为${PROBABILITY_TIER_LABELS[savedTier]}`, 'ok');
      } catch (err) {
        tierPicker.querySelector(`input[value="${savedTier}"]`).checked = true;
        toast(`更新概率估算档位失败。${err.message}`, 'err');
      } finally {
        savingTier = false;
      }
    });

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
  function importBreakdownMarkup(course) {
    const bd = course.breakdown;
    return bd
      ? `实${bd.total_real}/${course.capacity}<br/><span class="muted">预${bd.preset_count} 培${bd.plan_count} 高${bd.senior_count} 其${bd.other_count}</span>`
      : `参考 ${course.ref_enrolled}/${course.capacity}`;
  }

  function importProbabilityMarkup(course, saved) {
    const storedOverride = saved?.probability?.tier && saved.probability.tier !== 'plan';
    const probability = storedOverride ? saved.probability : course.probability;
    return `<span class="mini-pill ${pBadgeClass(probability?.p)}">${pText(probability)}</span>`;
  }

  function renderImportCandidates(containerId, list, checkPrefix, { preserveSelection = false, appendFrom = 0 } = {}) {
    const box = document.getElementById(containerId);
    if (!list.length) {
      box.innerHTML = `<div class="empty-state">暂无可导入的教学班数据。</div>`;
      updateImportSelectedCount();
      return;
    }

    const existingCourses = new Map(appState.courses.map((c) => [c.jxb_id, c]));
    const existingRows = appendFrom > 0 ? box.querySelector('tbody') : null;
    if (!existingRows) appendFrom = 0;
    const selections = new Map();
    if (preserveSelection) {
      box.querySelectorAll(`.${checkPrefix}-chk`).forEach((checkbox) => {
        selections.set(Number(checkbox.dataset.idx), {
          checked: checkbox.checked,
          desire: checkbox.closest('tr').querySelector('select').value,
        });
      });
    }
    const rows = list.slice(appendFrom).map((c, index) => {
      const idx = appendFrom + index;
      const saved = existingCourses.get(c.jxb_id);
      const selection = selections.get(idx);
      const desire = selection?.desire || 'normal';
      return `
        <tr>
          <td><input type="checkbox" class="${checkPrefix}-chk" data-idx="${idx}" aria-label="选择 ${esc(c.jxbmc)}" ${selection?.checked ? 'checked' : ''} /></td>
          <td>
            <div style="font-weight:700">${esc(c.jxbmc)} ${saved ? '<span class="mini-pill mini-p-high">已在课表</span>' : ''}</div>
            <div class="muted">${esc(c.kch_id)} · ${c.credits} 学分</div>
          </td>
          <td>${esc(c.teacher)}<div class="muted">${esc(c.teacher_title)}</div></td>
          <td>${esc((c.schedule_text || '').replace(/\n/g, ' / '))}<div class="muted">${esc(c.campus)}</div></td>
          <td class="imp-breakdown">${importBreakdownMarkup(c)}</td>
          <td class="imp-probability">${importProbabilityMarkup(c, saved)}</td>
          <td>
            <select class="select ${checkPrefix}-desire" data-idx="${idx}" aria-label="${esc(c.jxbmc)} 的想要程度">
              <option value="must" ${desire === 'must' ? 'selected' : ''}>特别想要</option>
              <option value="normal" ${desire === 'normal' ? 'selected' : ''}>一般</option>
              <option value="optional" ${desire === 'optional' ? 'selected' : ''}>可灵活丢弃</option>
            </select>
          </td>
        </tr>
      `;
    }).join('');

    if (existingRows) {
      existingRows.insertAdjacentHTML('beforeend', rows);
    } else {
      box.innerHTML = `
        <table class="imp-table">
          <thead>
            <tr>
              <th scope="col">选择</th>
              <th scope="col">教学班 / 课程号</th>
              <th scope="col">教师</th>
              <th scope="col">上课时间 / 校区</th>
              <th scope="col">实时人数明细</th>
              <th scope="col">选上概率</th>
              <th scope="col">想要程度</th>
            </tr>
          </thead>
          <tbody>${rows}</tbody>
        </table>
      `;
    }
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
    const total = document.querySelectorAll(`.${prefix}-chk`).length;
    const selectAll = document.getElementById(`${prefix === 'live' ? 'imp' : 'scan'}-check-all`);
    selectAll.checked = total > 0 && count === total;
    selectAll.indeterminate = count > 0 && count < total;
    document.getElementById('import-selected-count').textContent = `已勾选 ${count} 个教学班`;
  }

  function bindLiveSearch() {
    const form = document.getElementById('live-search-form');
    const dayInput = document.getElementById('imp-search-day');
    const startInput = document.getElementById('imp-search-start');
    const endInput = document.getElementById('imp-search-end');
    const countInput = document.getElementById('imp-search-count');
    const detailsInput = document.getElementById('imp-fetch-bd');
    const delayInput = document.getElementById('imp-delay');
    const searchButton = document.getElementById('btn-do-live-search');
    const continueButton = document.getElementById('btn-continue-live-search');
    const results = document.getElementById('imp-live-results');
    const status = document.getElementById('imp-search-status');
    const detailsStatus = document.getElementById('imp-search-details-status');
    let lastQuery = null;
    let nextOffset = null;
    let breakdownQueue = Promise.resolve();

    DAYS.forEach((label, index) => dayInput.add(new Option(label, String(index + 1))));
    for (let period = 1; period <= 13; period++) {
      startInput.add(new Option(`第 ${period} 节`, String(period)));
      endInput.add(new Option(`第 ${period} 节`, String(period)));
      countInput.add(new Option(`${period} 节`, String(period)));
    }

    function clearRangeError() {
      endInput.setCustomValidity('');
      endInput.removeAttribute('aria-invalid');
    }
    startInput.addEventListener('input', clearRangeError);
    endInput.addEventListener('input', clearRangeError);
    detailsInput.addEventListener('change', () => { delayInput.disabled = !detailsInput.checked; });

    function queueBreakdowns(query, candidates, startIndex) {
      if (!query.fetchDetails || !candidates.length) return;
      query.pendingDetails++;
      detailsStatus.textContent = '正在后台查询人数明细，可以先勾选课程。';

      breakdownQueue = breakdownQueue.then(async () => {
        try {
          if (lastQuery !== query) return;
          const res = await api().fetch_live_search_breakdowns(candidates, query.delayMs);
          if (lastQuery !== query) return;
          if (!res.ok) throw new Error(res.warning || res.error || '人数明细查询失败。');

          const detailsById = new Map((res.candidates || []).map((c) => [c.jxb_id, c]));
          const savedById = new Map(appState.courses.map((c) => [c.jxb_id, c]));
          const rows = results.querySelector('tbody')?.rows;
          candidates.forEach((candidate, offset) => {
            const index = startIndex + offset;
            const enriched = detailsById.get(candidate.jxb_id);
            if (!enriched?.breakdown || appState.liveCandidates[index]?.jxb_id !== candidate.jxb_id) return;
            appState.liveCandidates[index] = enriched;
            const row = rows?.[index];
            if (!row) return;
            row.querySelector('.imp-breakdown').innerHTML = importBreakdownMarkup(enriched);
            row.querySelector('.imp-probability').innerHTML = importProbabilityMarkup(enriched, savedById.get(enriched.jxb_id));
          });
          if (res.partial) query.detailWarning = res.warning || '部分人数明细查询失败。';
        } catch (err) {
          query.detailWarning = err.message;
        } finally {
          query.pendingDetails--;
          if (lastQuery === query && query.pendingDetails === 0) {
            detailsStatus.textContent = query.detailWarning
              ? `${query.detailWarning} 可在导入后点击「刷新明细」重试。`
              : '已更新人数明细。';
          }
        }
      });
    }

    async function runSearch(query, offset = 1) {
      const append = offset > 1;
      const continuingWithFocus = append && document.activeElement === continueButton;

      searchButton.disabled = true;
      continueButton.disabled = true;
      status.textContent = append ? '正在继续查询教务课程…' : '正在查询教务课程…';
      try {
        const res = await api().search_live_courses(query.keyword, false, query.delayMs, query.filter, offset);
        if (!res.ok) throw new Error(res.error || '教务搜索未返回结果');

        const previous = append ? appState.liveCandidates : [];
        const seen = new Set(previous.map((c) => c.jxb_id));
        const added = [];
        for (const candidate of res.candidates || []) {
          if (seen.has(candidate.jxb_id)) continue;
          seen.add(candidate.jxb_id);
          added.push(candidate);
        }
        if (!append) {
          lastQuery = query;
          detailsStatus.textContent = '';
        }
        appState.liveCandidates = [...previous, ...added];
        nextOffset = res.has_more && Number.isInteger(res.next_offset) && res.next_offset > offset ? res.next_offset : null;
        const count = appState.liveCandidates.length;
        status.textContent = append
          ? `本批新增 ${added.length} 个教学班，累计 ${count} 个。`
          : `找到 ${count} 个教学班。`;
        if (res.partial) status.textContent += ` ${res.warning || '部分课程查询失败，可重新搜索。'}`;
        if (nextOffset !== null) status.textContent += ' 还有课程可继续搜索。';
        if (!append || added.length) {
          renderImportCandidates('imp-live-results', appState.liveCandidates, 'live', { appendFrom: previous.length });
        }
        queueBreakdowns(query, added, previous.length);
      } catch (err) {
        const retained = appState.liveCandidates.length ? ' 已保留当前结果。' : '';
        status.textContent = `查询失败。${err.message}${retained}`;
      } finally {
        searchButton.disabled = false;
        continueButton.disabled = false;
        continueButton.classList.toggle('hidden', nextOffset === null);
        if (continuingWithFocus && [document.body, continueButton].includes(document.activeElement)) {
          (nextOffset === null ? status : continueButton).focus();
        }
      }
    }

    form.addEventListener('submit', (event) => {
      event.preventDefault();
      if (searchButton.disabled) return;
      const data = new FormData(form);
      const keyword = data.get('keyword').trim();
      const day = Number(data.get('day')) || null;
      const start_period = Number(data.get('start_period')) || null;
      const end_period = Number(data.get('end_period')) || null;
      const period_count = Number(data.get('period_count')) || null;
      const filter = day || start_period || end_period || period_count ? { day, start_period, end_period, period_count } : null;
      if (start_period !== null && end_period !== null && start_period > end_period) {
        endInput.setCustomValidity('结束节次应等于或晚于起始节次。');
        endInput.setAttribute('aria-invalid', 'true');
        endInput.reportValidity();
        return;
      }
      runSearch({
        keyword,
        fetchDetails: data.has('fetch_breakdowns'),
        delayMs: Number(data.get('delay_ms')) || 350,
        filter,
        pendingDetails: 0,
        detailWarning: '',
      });
    });

    continueButton.addEventListener('click', () => {
      if (lastQuery && nextOffset !== null && !searchButton.disabled) runSearch(lastQuery, nextOffset);
    });
  }

  // -------------------------
  // One-Click Arrangement Apply (High Availability)
  // -------------------------
  async function openApplyPreview(rank) {
    const arr = appState.arrangements.find((a) => a.rank === rank);
    if (!arr || appState.applying) return;
    const preview = { rank, ids: arr.jxb_ids, token: null };
    appState.applyPreview = preview;
    const dialog = document.getElementById('modal-apply');
    const body = document.getElementById('apply-body');
    const confirm = document.getElementById('btn-confirm-apply');
    const isCurrent = () => dialog.open && appState.applyPreview === preview;

    document.getElementById('apply-title').textContent = `确认选课方案 #${arr.rank}`;
    body.innerHTML = `<div class="empty-state" role="status">正在读取教务已选课程并计算变更…</div>`;
    confirm.disabled = true;
    openModal('modal-apply');

    try {
      const res = await api().preview_apply_arrangement(preview.ids);
      if (!isCurrent()) return;
      if (!res.ok || !res.preview_token) {
        body.innerHTML = `<div class="alert-box alert-danger" role="alert">无法生成执行计划。${esc(res.error || '请重新打开选课方案。')}</div>`;
        return;
      }
      preview.token = res.preview_token;
      const plan = res.plan;
      let html = '';
      if (plan.has_preset_drop) {
        html += `<div class="alert-box alert-danger">此方案将退选<strong>系统预置或调整的课程</strong>。退选后可能失去预置优先级。</div>`;
      } else {
        html += `<div class="alert-box alert-info">确认后先退选下方列出的课程，再优先选择标记为「特别想要」的教学班。</div>`;
      }

      html += `<div class="diff-section"><h2>保留 · ${plan.keep.length} 门</h2>`;
      html += plan.keep.length
        ? plan.keep.map((k) => `<div class="diff-item keep">${esc(k.jxbmc)} (${esc(k.kch_id)}) · ${esc(k.teacher)}</div>`).join('')
        : `<div class="muted">无</div>`;
      html += `</div>`;

      html += `<div class="diff-section"><h2>退选 · ${plan.to_drop.length} 门</h2>`;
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

      html += `<div class="diff-section"><h2>选入 · ${plan.to_enroll.length} 门</h2>`;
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

      body.innerHTML = html;
      confirm.disabled = plan.to_drop.length === 0 && plan.to_enroll.length === 0;
    } catch (err) {
      if (isCurrent()) {
        body.innerHTML = `<div class="alert-box alert-danger" role="alert">方案加载失败。${esc(err.message)}</div>`;
      }
    }
  }

  async function runApplyExecution() {
    const preview = appState.applyPreview;
    if (!preview?.token || appState.applying) return;
    const dialog = document.getElementById('modal-apply');
    const body = document.getElementById('apply-body');
    const delay = document.getElementById('apply-delay');
    const delayMs = Math.min(4000, Math.max(600, Number(delay.value) || 1000));
    const closeButtons = dialog.querySelectorAll('[data-close]');
    appState.applying = true;
    appState.applyPreview = null;
    dialog.setAttribute('closedby', 'none');
    closeButtons.forEach((button) => { button.disabled = true; });
    delay.disabled = true;
    document.getElementById('btn-confirm-apply').disabled = true;
    body.innerHTML = `<div class="empty-state" role="status">正在依次退课和选课。请保持应用开启，等待结果。</div>`;
    body.focus();

    try {
      const res = await api().execute_apply_arrangement(preview.ids, delayMs, preview.token);
      if (res.error && !(res.logs || []).length) {
        body.innerHTML = `<div class="alert-box alert-danger" role="alert">执行中断。${esc(res.error)}</div>`;
        if (res.preview_required) {
          body.insertAdjacentHTML('beforeend', '<div class="apply-retry"><button type="button" class="btn btn-secondary">重新生成执行预览</button></div>');
          body.querySelector('.apply-retry button').addEventListener('click', () => openApplyPreview(preview.rank));
        }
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
      body.innerHTML = `
        <div class="alert-box ${summaryCls}" role="status">
          执行完成：保持 ${res.kept_total || 0} 门 · 退课 ${(res.drop_total || 0) - (res.drop_failures || 0)}/${res.drop_total || 0} 成功 · 选课 ${(res.enroll_total || 0) - (res.enroll_failures || 0)}/${res.enroll_total || 0} 成功。已自动刷新教务页面。
        </div>
        ${logsHtml || '<div class="muted">无变更操作。</div>'}
      `;
      toast(res.ok ? '排列一键选取全部成功！' : '执行完成，部分条目失败请查看详情', res.ok ? 'ok' : 'warn');
    } catch (err) {
      body.innerHTML = `<div class="alert-box alert-danger" role="alert">执行异常。${esc(err.message)}</div>`;
    } finally {
      appState.applying = false;
      dialog.setAttribute('closedby', 'any');
      closeButtons.forEach((button) => { button.disabled = false; });
      delay.disabled = false;
    }
  }

  // -------------------------
  // Modal Utilities & Events
  // -------------------------
  function openModal(id) {
    const dialog = document.getElementById(id);
    if (!dialog.open) dialog.showModal();
  }
  function closeModal(id) {
    if (id === 'modal-apply' && appState.applying) return;
    document.getElementById(id).close();
  }

  function bindTabKeys(list) {
    list.addEventListener('keydown', (event) => {
      const tabs = [...list.querySelectorAll('[role="tab"]:not(.hidden)')];
      const current = tabs.indexOf(event.target);
      if (current === -1) return;
      let index;
      switch (event.key) {
        case 'ArrowLeft': index = (current + tabs.length - 1) % tabs.length; break;
        case 'ArrowRight': index = (current + 1) % tabs.length; break;
        case 'Home': index = 0; break;
        case 'End': index = tabs.length - 1; break;
        default: return;
      }
      event.preventDefault();
      tabs[index].focus();
      tabs[index].click();
    });
  }

  function bindEvents() {
    // Close modals
    document.querySelectorAll('[data-close]').forEach((btn) => {
      btn.addEventListener('click', () => closeModal(btn.dataset.close));
    });
    document.querySelectorAll('dialog').forEach((dialog) => {
      dialog.insertAdjacentHTML('beforeend', '<div class="toast-box modal-toast" role="status"></div>');
      if ('closedBy' in HTMLDialogElement.prototype) return;
      // Require both ends of the gesture to be on the backdrop in older WebViews.
      let pressedOutside = false;
      function outside(event) {
        const rect = dialog.getBoundingClientRect();
        return event.clientX < rect.left || event.clientX > rect.right
          || event.clientY < rect.top || event.clientY > rect.bottom;
      }
      dialog.addEventListener('pointerdown', (event) => { pressedOutside = outside(event); });
      dialog.addEventListener('pointerup', (event) => {
        if (pressedOutside && outside(event)) closeModal(dialog.id);
        pressedOutside = false;
      });
    });
    const applyDialog = document.getElementById('modal-apply');
    applyDialog.addEventListener('cancel', (event) => {
      if (appState.applying) event.preventDefault();
    });
    applyDialog.addEventListener('close', () => {
      if (!applyDialog.open) appState.applyPreview = null;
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
    document.querySelectorAll('[role="tablist"]').forEach(bindTabKeys);

    // Topbar actions
    document.getElementById('portal-status-pill').addEventListener('click', () => refreshPortalStatus(false));
    document.getElementById('btn-toggle-portal').addEventListener('click', async () => {
      try {
        const res = await api().show_portal_window();
        if (!res.ok) toast(res.error || '无法进入教务页', 'err');
      } catch (err) {
        toast(`无法进入教务页。${err.message}`, 'err');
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

    ['btn-open-import', 'btn-empty-import'].forEach((id) => {
      document.getElementById(id).addEventListener('click', () => {
        if (appState.liveCandidates.length) renderImportCandidates('imp-live-results', appState.liveCandidates, 'live', { preserveSelection: true });
        if (appState.scanCandidates.length) renderImportCandidates('imp-scan-results', appState.scanCandidates, 'scan', { preserveSelection: true });
        openModal('modal-import');
        updateImportSelectedCount();
      });
    });

    document.getElementById('btn-exit-preview').addEventListener('click', () => {
      appState.previewRank = null;
      renderTimetable();
      renderArrangements();
      document.getElementById('timetable-grid').parentElement.focus();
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

    const timetable = document.getElementById('timetable-grid');
    timetable.addEventListener('click', (e) => {
      const panel = e.target.closest('.tt-stack-panel');
      const course = e.target.closest('.tt-stack-course');
      if (panel && course) {
        const trigger = panel.previousElementSibling;
        if (supportsPopover) panel.hidePopover();
        else panel.close();
        trigger.focus({ preventScroll: true });
        openCourseDetail(course, trigger);
        return;
      }

      if (!supportsPopover) {
        if (panel && e.target.closest('.tt-stack-close')) panel.close();
        const stack = e.target.closest('.tt-stack');
        if (stack) {
          stack.focus({ preventScroll: true });
          document.getElementById(stack.getAttribute('aria-controls')).showModal();
        }
      }

      const card = e.target.closest('.tt-card[data-jxb]');
      if (card) openCourseDetail(card);
    });

    // Arrangement actions
    document.getElementById('arrangement-strategy').addEventListener('change', (e) => {
      changeArrangementStrategy(e.target.value);
    });
    document.getElementById('arrangements-list').addEventListener('click', (e) => {
      const pv = e.target.closest('.btn-arr-preview');
      if (pv) {
        const r = Number(pv.dataset.rank);
        appState.previewRank = appState.previewRank === r ? null : r;
        renderTimetable();
        renderArrangements();
        document.querySelector(`.btn-arr-preview[data-rank="${r}"]`).focus();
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
        openCourseDetail(dBtn);
        return;
      }
      const delBtn = e.target.closest('.btn-pool-del');
      if (delBtn) {
        const res = await api().delete_course(delBtn.dataset.jxb);
        applyAppState(res.state);
        toast('已从课表移除', 'ok');
      }
    });

    const detailDialog = document.getElementById('modal-detail');
    detailDialog.addEventListener('close', () => {
      const trigger = appState.detailTrigger;
      if (!trigger || detailDialog.open) return;
      appState.detailTrigger = null;
      const focused = document.activeElement;
      if (trigger.isConnected || (focused !== document.body && !detailDialog.contains(focused))) return;
      if (trigger.matches('.tt-stack')) {
        (document.getElementById(trigger.id) || timetable.parentElement).focus();
        return;
      }
      const selector = trigger.matches('.tt-card') ? '.tt-card' : '.btn-pool-detail';
      const replacement = [...document.querySelectorAll(selector)].find((button) => button.dataset.jxb === trigger.dataset.jxb);
      replacement?.focus();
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
        document.querySelectorAll('#modal-import .mtab-btn').forEach((tab) => setTabSelection(tab, tab === btn));
        updateImportSelectedCount();
      });
    });

    bindLiveSearch();

    // Page Scan
    document.getElementById('btn-do-page-scan').addEventListener('click', async () => {
      const fetchBd = document.getElementById('scan-fetch-bd').checked;
      const statusEl = document.getElementById('scan-status');
      const btn = document.getElementById('btn-do-page-scan');
      btn.disabled = true;
      statusEl.textContent = '正在扫描教务页中已展开的教学班...';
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
      } catch (err) {
        statusEl.textContent = `扫描失败。${err.message}`;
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
    const manualTierOptions = document.getElementById('man-tier-options');
    manualTierOptions.innerHTML = probabilityTierOptions('man');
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
      const tier = manualTierOptions.querySelector('input:checked').value;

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
        manual_preset: tier === 'preset',
        manual_senior: tier === 'senior',
        breakdown: {
          preset_count: preset,
          senior_count: senior,
          plan_count: plan,
          other_count: 0,
          total_real: preset + senior + plan,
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
      document.getElementById('man-tier-plan').checked = true;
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
