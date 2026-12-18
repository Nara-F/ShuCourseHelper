(() => {
  'use strict';

  const DAYS = ['星期一', '星期二', '星期三', '星期四', '星期五', '星期六', '星期日'];
  const PROBABILITY_TIER_LABELS = { plan: '培养方案', senior: '高年级', preset: '预制' };
  const ROUND1_STRATEGIES = [
    { key: 'balanced', label: '综合排序', shortLabel: '综合' },
    { key: 'joint_probability', label: '全选概率最高', shortLabel: '全选' },
    { key: 'stable_courses', label: '稳选更多', shortLabel: '稳选' },
  ];
  const ENROLLED_PLAN_ID = 'enrolled';
  const supportsPopover = 'popover' in HTMLElement.prototype;

  const appState = {
    mode: 'round1', // round1 | round2
    courses: [],
    arrangements: [],
    arrangementsByStrategy: {},
    arrangementStrategy: null,
    stableProbabilityPercent: null,
    selectedSyncedAt: '',
    selectedCount: 0,
    round2SelectedSyncedAt: '',
    round2SelectedCount: 0,
    round2SkippedFullCount: 0,
    portalStatus: null,
    grabStatus: null,
    grabSelectedRank: null,
    grabMonitorMode: false,
    timetableView: 'all', // all | enrolled
    previewPlanId: null,
    previewRank: null, // null = show all / enrolled view
    compareIds: [], // unified plan IDs ('enrolled' or '<strategy>:<rank>')
    compareRanks: [], // ranks in active strategy (synced for backwards compat)
    diffBaseId: null,
    diffBaseRank: null,
    diffOnlyChanges: false,
    diffPreviewActive: false,
    activeTab: 'arrangements',
    liveCandidates: [],
    scanCandidates: [],
    detailJxbId: null,
    detailTrigger: null,
    applyPreview: null,
    applying: false,
  };
  let requestedArrangementStrategy = null;
  let grabPollTimer = null;
  let grabCountdownTimer = null;
  let grabPollSnapshotMs = 0;
  let grabPollAtMono = 0;
  let round2HideFullInitialized = false;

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

  function capText(cap) {
    return cap > 0 ? String(cap) : '?';
  }

  function courseEnrolledCount(c) {
    if (!c) return 0;
    const raw = (c.breakdown && c.breakdown.total_real != null)
      ? Math.max(0, Number(c.breakdown.total_real) || 0)
      : Math.max(0, Number(c.ref_enrolled) || 0);
    const cap = Number(c.capacity || 0);
    if (c.is_enrolled && cap > 0 && raw > cap) return cap;
    return raw;
  }

  function courseRemainingSeats(c) {
    const cap = Number(c?.capacity || 0);
    if (cap <= 0) return null;
    return cap - courseEnrolledCount(c);
  }

  function isCourseFull(c) {
    if (c?.is_enrolled) return false;
    const rem = courseRemainingSeats(c);
    return rem !== null && rem <= 0;
  }

  function seatBadgeMarkup(c, { showEnrolled = false } = {}) {
    if (showEnrolled && c?.is_enrolled) {
      return '<span class="mini-pill mini-enrolled" title="教务当前已选">已选</span>';
    }
    const rem = courseRemainingSeats(c);
    if (rem === null) {
      return '<span class="mini-pill mini-p-na" title="课容量待补全">容量待补全</span>';
    }
    if (rem <= 0) {
      return `<span class="mini-pill mini-conflict" title="当前已满">${rem < 0 ? `超容 ${Math.abs(rem)}` : '已满'}</span>`;
    }
    if (rem <= 3) {
      return `<span class="mini-pill mini-p-mid" title="剩余名额紧张">余 ${rem}</span>`;
    }
    return `<span class="mini-pill mini-p-high" title="当前剩余名额">余 ${rem}</span>`;
  }

  function formatCountdownMs(ms) {
    const clamped = Math.max(0, Math.floor(ms));
    const totalSec = Math.floor(clamped / 1000);
    const hrs = Math.floor(totalSec / 3600);
    const mins = Math.floor((totalSec % 3600) / 60);
    const secs = totalSec % 60;
    const tenths = Math.floor((clamped % 1000) / 100);
    const pad2 = (n) => String(n).padStart(2, '0');
    return `${pad2(hrs)}:${pad2(mins)}:${pad2(secs)}.${tenths}`;
  }

  function isGrabActiveStatus(st) {
    return Boolean(st && ['armed', 'prewarming', 'running', 'verifying', 'cancelling'].includes(st.status));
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
    const prevPreview = getActivePreviewPlan();
    const prevCompared = getSelectedDiffPlans();
    const prevDiffBase = resolveDiffPlan(getEffectiveDiffBaseId());

    const prevMode = appState.mode;
    appState.mode = st.mode || 'round1';
    appState.courses = st.courses || [];
    appState.arrangements = st.arrangements || [];
    appState.arrangementStrategy = st.arrangement_strategy || 'balanced';
    const activeStratKey = activeStrategyKey();
    appState.arrangementsByStrategy = st.arrangements_by_strategy && typeof st.arrangements_by_strategy === 'object'
      ? { ...st.arrangements_by_strategy }
      : { [activeStratKey]: appState.arrangements };
    if (!Array.isArray(appState.arrangementsByStrategy[activeStratKey])) {
      appState.arrangementsByStrategy[activeStratKey] = appState.arrangements;
    }
    appState.stableProbabilityPercent = st.stable_probability_percent;
    appState.selectedSyncedAt = st.selected_synced_at || (appState.mode === 'round2' ? (st.round2_selected_synced_at || '') : '');
    appState.selectedCount = Number(
      st.selected_count ?? appState.courses.filter((c) => c.is_enrolled).length
    );
    appState.round2SelectedSyncedAt = st.round2_selected_synced_at || '';
    appState.round2SelectedCount = Number(st.round2_selected_count ?? appState.selectedCount);
    appState.round2SkippedFullCount = Number(st.round2_skipped_full_count || 0);
    if (st.grab_status) {
      appState.grabStatus = st.grab_status;
      grabPollSnapshotMs = Number(st.grab_status.remaining_ms || 0);
      grabPollAtMono = Date.now();
    }

    if (prevMode !== appState.mode) {
      appState.timetableView = 'all';
      appState.previewPlanId = null;
      appState.previewRank = null;
      appState.compareIds = [];
      appState.compareRanks = [];
      appState.diffBaseId = null;
      appState.diffBaseRank = null;
      appState.diffPreviewActive = false;
      appState.liveCandidates = [];
      appState.scanCandidates = [];
      const diffModal = document.getElementById('modal-arr-diff');
      if (diffModal?.open) diffModal.close();
    }

    if (appState.mode === 'round2' && (prevMode !== 'round2' || !round2HideFullInitialized)) {
      const hideFullEl = document.getElementById('imp-hide-full');
      if (hideFullEl) hideFullEl.checked = true;
      round2HideFullInitialized = true;
    }

    const remapPlanId = (oldPlan) => {
      if (!oldPlan) return null;
      if (oldPlan.isEnrolledPlan) {
        return buildEnrolledPlan() ? ENROLLED_PLAN_ID : null;
      }
      const stratKey = oldPlan.strategy || activeStrategyKey();
      const pool = getStrategyArrangements(stratKey);
      const ids = new Set(oldPlan.jxb_ids || []);
      const matched = pool.find((arr) => arr.jxb_ids.length === ids.size
        && arr.jxb_ids.every((id) => ids.has(id)));
      return matched ? makePlanId(stratKey, matched.rank) : null;
    };

    if (prevMode === appState.mode && prevPreview) {
      appState.previewPlanId = remapPlanId(prevPreview);
    }
    if (prevMode === appState.mode && prevCompared.length) {
      const remapped = [];
      for (const oldPlan of prevCompared) {
        const nextId = remapPlanId(oldPlan);
        if (nextId && !remapped.includes(nextId)) remapped.push(nextId);
      }
      appState.compareIds = remapped;
      const nextBaseId = remapPlanId(prevDiffBase);
      appState.diffBaseId = nextBaseId && remapped.includes(nextBaseId)
        ? nextBaseId
        : (remapped[0] ?? null);
    }
    syncLegacyRankFields();
    if (getSelectedDiffPlans().length < 2) {
      appState.diffPreviewActive = false;
    }

    if (isGrabActiveStatus(appState.grabStatus)) {
      startGrabPolling();
    }

    renderModeUI();
    renderTimetable();
    renderSidebar();
    if (document.getElementById('modal-arr-diff')?.open) {
      renderArrDiffModal();
    }
    if (document.getElementById('modal-import')?.open && appState.liveCandidates.length) {
      renderLiveSearchCandidates({ preserveSelection: true });
    }
  }

  function renderRound2WorkflowBar() {
    const syncEl = document.getElementById('r2-sync-status');
    const grabStatusEl = document.getElementById('r2-grab-bar-status');
    const grabBtn = document.getElementById('btn-r2-open-grab');
    const strategyDesc = document.getElementById('round2-strategy-desc');
    if (syncEl) {
      if (appState.round2SelectedSyncedAt) {
        const timePart = appState.round2SelectedSyncedAt.slice(11, 19);
        syncEl.textContent = `已同步 ${appState.round2SelectedCount} 门教务已选课（${timePart}）`;
      } else if (appState.round2SelectedCount > 0) {
        syncEl.textContent = `课表含 ${appState.round2SelectedCount} 门已选课程`;
      } else {
        syncEl.textContent = '请先一键导入教务中全部已选课程';
      }
    }
    if (strategyDesc) {
      strategyDesc.textContent = appState.round2SkippedFullCount > 0
        ? `已取消概率计算（默认 100%），仅按可选课程数从高到低排列；已自动跳过 ${appState.round2SkippedFullCount} 个已满未选班。`
        : '已取消概率计算（默认 100%），仅按可选课程数从高到低排列。';
    }
    const gst = appState.grabStatus;
    if (grabStatusEl && grabBtn) {
      if (isGrabActiveStatus(gst)) {
        if (gst.waiting_for_backup && gst.status !== 'cancelling') {
          grabStatusEl.textContent = '已暂停提交 · 等待备链就绪';
          grabBtn.textContent = '查看抢课进度';
        } else if (gst.status === 'armed') {
          const liveRem = Math.max(0, grabPollSnapshotMs - (Date.now() - grabPollAtMono));
          grabStatusEl.textContent = gst.keepalive_warning || `待命中 · 距开抢 ${formatCountdownMs(liveRem)}`;
          grabBtn.textContent = '查看倒计时';
        } else if (gst.status === 'prewarming') {
          grabStatusEl.textContent = '开抢前预热中…';
          grabBtn.textContent = '查看抢课进度';
        } else if (gst.status === 'cancelling') {
          grabStatusEl.textContent = '正在安全停止任务…';
          grabBtn.textContent = '查看状态';
        } else if (gst.status === 'verifying') {
          grabStatusEl.textContent = '最终课表核验中…';
          grabBtn.textContent = '查看核验进度';
        } else {
          const suffix = gst.in_probe_mode ? '（404/拥堵探测中）' : `（第 ${gst.wave_count || 1} 轮）`;
          grabStatusEl.textContent = `正在高速抢课${suffix}`;
          grabBtn.textContent = '查看实时监控';
        }
      } else if (gst && gst.status === 'completed' && gst.summary) {
        const unv = gst.summary.verified === false ? '（待核验）' : '';
        grabStatusEl.textContent = `上次抢课${unv}：退 ${gst.summary.drop_success}/${gst.summary.drop_total} · 选 ${gst.summary.enroll_success}/${gst.summary.enroll_total}`;
        grabBtn.textContent = '开始抢课';
      } else {
        grabStatusEl.textContent = '选定方案与时间，支持长时间 404 / 高并发抗压重试';
        grabBtn.textContent = '开始抢课';
      }
    }
  }

  function renderModeUI() {
    document.querySelectorAll('.mode-btn').forEach((button) => {
      const current = button.dataset.mode === appState.mode;
      button.classList.toggle('active', current);
      button.setAttribute('aria-pressed', String(current));
    });
    const secondRound = appState.mode === 'round2';
    document.getElementById('tab-arrangements').classList.remove('hidden');
    document.getElementById('tab-enrolled')?.classList.remove('hidden');
    document.getElementById('tab-round2').classList.toggle('hidden', !secondRound);
    document.getElementById('btn-import-selected')?.classList.toggle('hidden', secondRound);
    document.getElementById('round2-workflow-bar')?.classList.toggle('hidden', !secondRound);
    document.getElementById('arrangement-strategy')?.classList.toggle('hidden', secondRound);
    document.getElementById('round2-strategy-note')?.classList.toggle('hidden', !secondRound);
    document.getElementById('probability-help')?.classList.toggle('hidden', secondRound);
    document.querySelectorAll('.round2-only-item').forEach((el) => el.classList.toggle('hidden', !secondRound));

    const subtitle = document.getElementById('workspace-subtitle');
    if (subtitle) {
      subtitle.textContent = secondRound
        ? '二轮选课：先导入全部已选课程，再筛选未满课程、生成方案并定时抢课。'
        : '预排每周课表，查看课程冲突与选课概率。';
    }
    const refreshLabel = document.getElementById('btn-refresh-bd-label');
    const refreshBtn = document.getElementById('btn-refresh-bd');
    if (refreshLabel && refreshBtn && !refreshBtn.disabled) {
      refreshLabel.textContent = secondRound ? '刷新余量' : '刷新明细';
      refreshBtn.title = secondRound ? '快速刷新已导入课程的实时剩余名额' : '刷新已导入课程的实时人数明细';
    }
    document.getElementById('sidebar-description').textContent = secondRound
      ? '按可选课程数由高到低推荐方案并定时抢课' : '预览无冲突的课程组合';

    // Adapt import modal controls to Round 1 vs Round 2
    document.getElementById('imp-hide-full-wrap')?.classList.toggle('hidden', !secondRound);
    document.getElementById('imp-fetch-bd-wrap')?.classList.toggle('hidden', secondRound);
    document.getElementById('imp-delay-wrap')?.classList.toggle('hidden', secondRound);
    document.getElementById('scan-fetch-bd-wrap')?.classList.toggle('hidden', secondRound);
    document.getElementById('man-enrolled-wrap')?.classList.toggle('hidden', !secondRound);
    document.getElementById('man-tier-fieldset')?.classList.toggle('hidden', secondRound);
    document.querySelectorAll('.round1-only-field').forEach((el) => el.classList.toggle('hidden', secondRound));

    renderRound2WorkflowBar();
    switchSidebarTab(appState.activeTab);
  }

  function switchSidebarTab(tab) {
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
      appState.portalStatus = st;
      const portalStartBtn = document.getElementById('btn-grab-portal-start');
      if (portalStartBtn) {
        portalStartBtn.disabled = !st?.xkkssj;
        if (st?.xkkssj) portalStartBtn.title = `本轮开始时间：${st.xkkssj}`;
      }

      const pill = document.getElementById('portal-status-pill');
      const txt = document.getElementById('portal-status-text');
      if (st.ready) {
        pill.className = 'status-pill ready';
        const termStr = [st.xkxnmc, st.xkxqmc ? st.xkxqmc + '学期' : '', st.xklcmc].filter(Boolean).join(' ');
        txt.textContent = termStr ? `已就绪 · ${termStr}` : '教务选课页已就绪';
      } else if (st.error && /WebView2|教务界面响应超时|教务页面请求超时/.test(st.error)) {
        pill.className = 'status-pill warn';
        txt.textContent = st.error;
      } else if (st.connected && /^https?:\/\/(?:jwxt|byxk)\.shu\.edu\.cn(?:\/|$)/i.test(st.url)) {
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

  const SCHEDULE_SEGMENT_RE = /(?:星期|周)\s*([一二三四五六日天1-7])\s*第?\s*(\d{1,2})(?:\s*[-~—至]\s*(\d{1,2}))?\s*节?/g;

  function hasEarlyMorning(course) {
    if (Array.isArray(course?.slots) && course.slots.length) {
      return course.slots.some((slot) => slot.start_period <= 2 && slot.end_period >= 1);
    }
    const text = String(course?.schedule_text || '');
    for (const m of text.matchAll(SCHEDULE_SEGMENT_RE)) {
      const a = Number(m[2]);
      const b = Number(m[3] || m[2]);
      if (Math.max(1, Math.min(a, b)) <= 2) return true;
    }
    return false;
  }

  function countEarlyMorningSlots(course) {
    if (Array.isArray(course?.slots) && course.slots.length) {
      return course.slots.filter((slot) => slot.start_period <= 2 && slot.end_period >= 1).length;
    }
    let count = 0;
    const text = String(course?.schedule_text || '');
    for (const m of text.matchAll(SCHEDULE_SEGMENT_RE)) {
      const a = Number(m[2]);
      const b = Number(m[3] || m[2]);
      if (Math.max(1, Math.min(a, b)) <= 2) count++;
    }
    return count;
  }

  function slotOverlapUnits(a, b) {
    if (!a || !b || a.day !== b.day) return 0;
    const start = Math.max(a.start_period, b.start_period);
    const end = Math.min(a.end_period, b.end_period);
    if (start > end) return 0;
    let weekCount = 16;
    if (a.weeks?.length && b.weeks?.length) {
      const setA = new Set(a.weeks);
      weekCount = b.weeks.filter((w) => setA.has(w)).length;
      if (!weekCount) return 0;
    }
    return (end - start + 1) * weekCount;
  }

  function analyzeCandidateConflicts(candidate, poolCourses = appState.courses) {
    const candSlots = candidate?.slots || [];
    let isSaved = false;
    let hasSameKch = false;
    let overlapUnits = 0;
    const conflicts = [];

    for (const other of poolCourses) {
      if (other.jxb_id === candidate.jxb_id) {
        isSaved = true;
        continue;
      }
      if (candidate.kch_id && other.kch_id && candidate.kch_id === other.kch_id) {
        hasSameKch = true;
      }
      let units = 0;
      for (const sA of candSlots) {
        for (const sB of other.slots || []) {
          units += slotOverlapUnits(sA, sB);
        }
      }
      if (units > 0) {
        overlapUnits += units;
        conflicts.push({
          jxb_id: other.jxb_id,
          jxbmc: other.jxbmc || other.kcmc,
          kch_id: other.kch_id,
          units,
        });
      }
    }

    return {
      count: conflicts.length,
      overlapUnits,
      conflicts,
      hasSameKch,
      isSaved,
    };
  }

  function activeStrategyKey() {
    return appState.mode === 'round2' ? 'course_count' : (appState.arrangementStrategy || 'balanced');
  }

  function makePlanId(strategyKey, rank) {
    return `${strategyKey}:${rank}`;
  }

  function parsePlanId(planId) {
    if (!planId || planId === ENROLLED_PLAN_ID) return { strategy: ENROLLED_PLAN_ID, rank: 0 };
    const text = String(planId);
    const sep = text.lastIndexOf(':');
    if (sep < 0) return { strategy: activeStrategyKey(), rank: Number(text) || 0 };
    return { strategy: text.slice(0, sep), rank: Number(text.slice(sep + 1)) || 0 };
  }

  function strategyMeta(strategyKey) {
    if (strategyKey === ENROLLED_PLAN_ID) {
      return { key: ENROLLED_PLAN_ID, label: '目前课表', shortLabel: '目前课表' };
    }
    return ROUND1_STRATEGIES.find((s) => s.key === strategyKey)
      || { key: 'course_count', label: '二轮推荐', shortLabel: '二轮' };
  }

  function getEnrolledCourses() {
    return appState.courses.filter((c) => Boolean(c.is_enrolled));
  }

  function getStrategyArrangements(strategyKey) {
    const list = appState.arrangementsByStrategy?.[strategyKey];
    if (Array.isArray(list)) return list;
    return strategyKey === activeStrategyKey() ? appState.arrangements : [];
  }

  function buildEnrolledPlan() {
    const enrolled = getEnrolledCourses();
    if (!enrolled.length) return null;
    const isRound2 = appState.mode === 'round2';
    const stableThreshold = (Number(appState.stableProbabilityPercent || 80)) / 100;
    let totalCredits = 0;
    let mustCount = 0;
    let normalCount = 0;
    let optionalCount = 0;
    let joint = 1.0;
    let expected = 0.0;
    let stableCount = 0;
    let hasUnfetched = false;

    for (const c of enrolled) {
      totalCredits += Number(c.credits || 0);
      if (c.desire === 'must') mustCount++;
      else if (c.desire === 'optional') optionalCount++;
      else normalCount++;
      if (isRound2) {
        expected += 1.0;
        stableCount++;
      } else {
        const p = c.probability?.p;
        if (p == null) {
          hasUnfetched = true;
          joint *= 0.5;
          expected += 0.5;
        } else {
          joint *= p;
          expected += p;
          if (p >= stableThreshold) stableCount++;
        }
      }
    }
    const avgPercent = enrolled.length ? (expected / enrolled.length) * 100 : 0;
    return {
      diffId: ENROLLED_PLAN_ID,
      id: ENROLLED_PLAN_ID,
      strategy: ENROLLED_PLAN_ID,
      rank: 0,
      isEnrolledPlan: true,
      jxb_ids: enrolled.map((c) => c.jxb_id),
      courses: enrolled,
      total_count: enrolled.length,
      total_credits: Math.round(totalCredits * 10) / 10,
      must_count: mustCount,
      normal_count: normalCount,
      optional_count: optionalCount,
      joint_probability: isRound2 ? 1.0 : joint,
      joint_percent: isRound2 ? 100.0 : Math.round(joint * 1000) / 10,
      avg_percent: isRound2 ? 100.0 : Math.round(avgPercent * 10) / 10,
      expected_courses: Math.round(expected * 100) / 100,
      stable_count: stableCount,
      has_unfetched: isRound2 ? false : hasUnfetched,
    };
  }

  function wrapStrategyArrangement(arr, strategyKey) {
    if (!arr) return null;
    const diffId = makePlanId(strategyKey, arr.rank);
    return {
      ...arr,
      diffId,
      id: diffId,
      strategy: strategyKey,
      isEnrolledPlan: false,
    };
  }

  function resolveDiffPlan(planId) {
    if (!planId) return null;
    if (planId === ENROLLED_PLAN_ID) return buildEnrolledPlan();
    const { strategy, rank } = parsePlanId(planId);
    const list = getStrategyArrangements(strategy);
    const arr = list.find((a) => a.rank === rank);
    return arr ? wrapStrategyArrangement(arr, strategy) : null;
  }

  function getEffectiveCompareIds() {
    if (appState.compareIds.length) return appState.compareIds;
    if (appState.compareRanks.length) {
      const strat = activeStrategyKey();
      return appState.compareRanks.map((r) => makePlanId(strat, r));
    }
    return [];
  }

  function getEffectiveDiffBaseId() {
    if (appState.diffBaseId) return appState.diffBaseId;
    if (appState.diffBaseRank != null) {
      return makePlanId(activeStrategyKey(), appState.diffBaseRank);
    }
    return null;
  }

  function syncLegacyRankFields() {
    const activeStrat = activeStrategyKey();
    appState.compareRanks = appState.compareIds
      .filter((id) => id !== ENROLLED_PLAN_ID && parsePlanId(id).strategy === activeStrat)
      .map((id) => parsePlanId(id).rank);
    if (appState.diffBaseId && appState.diffBaseId !== ENROLLED_PLAN_ID && parsePlanId(appState.diffBaseId).strategy === activeStrat) {
      appState.diffBaseRank = parsePlanId(appState.diffBaseId).rank;
    } else {
      appState.diffBaseRank = null;
    }
    if (appState.previewPlanId && appState.previewPlanId !== ENROLLED_PLAN_ID && parsePlanId(appState.previewPlanId).strategy === activeStrat) {
      appState.previewRank = parsePlanId(appState.previewPlanId).rank;
    } else if (!appState.previewPlanId) {
      appState.previewRank = null;
    }
  }

  function getActivePreviewPlan() {
    if (appState.previewPlanId) return resolveDiffPlan(appState.previewPlanId);
    if (appState.previewRank != null) {
      return resolveDiffPlan(makePlanId(activeStrategyKey(), appState.previewRank));
    }
    return null;
  }

  function getSelectedDiffPlans() {
    const ids = getEffectiveCompareIds();
    const seen = new Set();
    const result = [];
    for (const id of ids) {
      if (seen.has(id)) continue;
      const plan = resolveDiffPlan(id);
      if (plan) {
        seen.add(id);
        result.push(plan);
      }
    }
    return result;
  }

  function getSelectedDiffArrangements() {
    return getSelectedDiffPlans();
  }

  function getDiffBaseArrangement(selectedPlans) {
    if (!selectedPlans.length) return null;
    const baseId = getEffectiveDiffBaseId();
    return selectedPlans.find((p) => p.diffId === baseId) || selectedPlans[0];
  }

  function isCrossStrategySelection(selectedPlans) {
    if (appState.mode === 'round2') return false;
    const strategies = new Set(selectedPlans.filter((p) => !p.isEnrolledPlan).map((p) => p.strategy));
    if (strategies.size > 1) return true;
    const activeStrat = activeStrategyKey();
    return [...strategies].some((s) => s !== activeStrat);
  }

  function formatPlanLabel(plan, selectedPlans = [], { withPrefix = false, full = false } = {}) {
    if (!plan) return '';
    if (plan.isEnrolledPlan) return full ? '目前课表（已选）' : '目前课表';
    const cross = withPrefix || isCrossStrategySelection(selectedPlans);
    if (cross && appState.mode !== 'round2') {
      return `${strategyMeta(plan.strategy).shortLabel} #${plan.rank}`;
    }
    return full ? `方案 #${plan.rank}` : `#${plan.rank}`;
  }

  function buildTimetableDiffContext() {
    if (!appState.diffPreviewActive) return null;
    const selected = getSelectedDiffPlans();
    if (selected.length < 2) return null;
    const base = getDiffBaseArrangement(selected);
    const plansByJxb = new Map();
    for (const plan of selected) {
      for (const jxbId of plan.jxb_ids) {
        if (!plansByJxb.has(jxbId)) plansByJxb.set(jxbId, []);
        plansByJxb.get(jxbId).push(plan);
      }
    }
    const metaByJxb = new Map();
    let commonCount = 0;
    let diffCount = 0;
    for (const [jxbId, plans] of plansByJxb.entries()) {
      const planIds = plans.map((p) => p.diffId);
      const ranks = plans.map((p) => p.rank);
      let role = 'alt';
      let label = plans.map((p) => `+${formatPlanLabel(p, selected)}`).join(' ');
      if (plans.length === selected.length) {
        role = 'common';
        label = base.isEnrolledPlan ? '保留' : '共有';
        commonCount++;
      } else if (planIds.includes(base.diffId)) {
        role = 'base';
        if (plans.length === 1) {
          label = base.isEnrolledPlan ? '仅目前课表' : `仅 ${formatPlanLabel(base, selected)}`;
        } else {
          label = plans.map((p) => formatPlanLabel(p, selected)).join(' ');
        }
        diffCount++;
      } else {
        diffCount++;
      }
      metaByJxb.set(jxbId, { ranks, planIds, role, label });
    }
    return { selected, base, metaByJxb, commonCount, diffCount };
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

  function renderTimetableStack(cluster, day, kchCounts, diffCtx = null) {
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
    const overlaps = !diffCtx && events.some((ev) => ev.hasRealTimeConflict);
    const splitWeeks = events.some((ev) => ev.hasSplitWeekShare);
    const hasDiffChoices = Boolean(diffCtx && byClass.size > 1);
    const first = events[0].course;
    const summary = first.kcmc || first.jxbmc;
    const list = [...byClass.values()].map((entries) => {
      const { course } = entries[0];
      const { probability } = course;
      const diffMeta = diffCtx?.metaByJxb.get(course.jxb_id);
      const isRound2 = appState.mode === 'round2';
      const times = [...new Set(entries.map(({ start, end, slot }) =>
        [periodLabel(start, end), slot.week_label].filter(Boolean).join(' · ')))];
      const statusPill = isRound2
        ? seatBadgeMarkup(course, { showEnrolled: true })
        : `<span class="mini-pill ${pBadgeClass(probability?.p)}">${pText(probability)}</span>`;
      return `
        <li>
          <button type="button" class="tt-stack-course" data-jxb="${esc(course.jxb_id)}">
            <span class="tt-stack-course-title">${esc(course.jxbmc || course.kcmc)}</span>
            ${statusPill}
            <span class="tt-stack-course-meta">${esc(course.teacher || '未知教师')} · ${esc(times.join(' / '))}</span>
            <span class="tt-stack-course-tags">
              ${diffMeta ? `<span class="mini-pill mini-diff-${esc(diffMeta.role)}">${esc(diffMeta.label)}</span>` : ''}
              ${!isRound2 && course.is_enrolled ? '<span class="mini-pill mini-enrolled">已选</span>' : ''}
              <span class="desire-pill ${esc(course.desire)}">${desireLabel(course.desire)}</span>
              ${!diffCtx && entries.some((ev) => ev.hasRealTimeConflict) ? '<span class="mini-pill mini-conflict">重叠</span>' : ''}
              ${entries.some((ev) => ev.hasSplitWeekShare) ? '<span class="mini-pill mini-split">错周</span>' : ''}
              ${kchCounts.get(course.kch_id) > 1 ? '<span class="mini-pill mini-same">同课号</span>' : ''}
            </span>
          </button>
        </li>`;
    }).join('');

    const caption = hasDiffChoices
      ? '多方案差异对比'
      : overlaps ? '时间重叠' : splitWeeks ? '错周上课' : '查看上课安排';

    return `
      <button type="button" id="${id}-trigger"
              class="tt-card tt-stack${start === end ? ' is-short' : ''}${overlaps ? ' is-time-conflict' : ''}${hasDiffChoices ? ' is-diff-stack' : ''}"
              style="--start:${start - 1};--span:${end - start + 1};"
              ${supportsPopover ? `popovertarget="${id}"` : ''} aria-controls="${id}" aria-haspopup="dialog"
              aria-label="${title}，${count}${hasDiffChoices ? '，多方案差异' : overlaps ? '，时间重叠' : ''}${splitWeeks ? '，含错周' : ''}">
        <span class="tt-stack-heading">
          ${count}<span class="tt-stack-icon" aria-hidden="true"></span>
        </span>
        <span class="tt-card-title tt-stack-summary">${esc(summary)}${byClass.size > 1 ? ' 等' : ''}</span>
        <span class="tt-stack-caption">${caption}</span>
      </button>
      <dialog id="${id}" class="tt-stack-panel" ${supportsPopover ? 'popover="auto"' : ''} aria-labelledby="${id}-title">
        <div class="tt-stack-panel-heading">
          <div>
            <h3 id="${id}-title">${title}</h3>
            <p>${count}${hasDiffChoices ? ' · 点击查看教学班详情' : ''}</p>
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
    const openDiffBtn = document.getElementById('btn-open-diff-modal');

    const diffCtx = buildTimetableDiffContext();
    const preview = diffCtx ? null : getActivePreviewPlan();
    const enrolledCourses = getEnrolledCourses();
    const enrolledViewActive = !diffCtx && !preview && appState.timetableView === 'enrolled';
    const visibleCourses = diffCtx
      ? appState.courses.filter((course) => diffCtx.metaByJxb.has(course.jxb_id))
      : preview
        ? appState.courses.filter((course) => preview.jxb_ids.includes(course.jxb_id))
        : enrolledViewActive
          ? enrolledCourses
          : appState.courses;

    const ttEnrolledBadge = document.getElementById('badge-tt-enrolled');
    if (ttEnrolledBadge) ttEnrolledBadge.textContent = String(enrolledCourses.length);
    const btnViewAll = document.getElementById('btn-view-all');
    const btnViewEnrolled = document.getElementById('btn-view-enrolled');
    if (btnViewAll && btnViewEnrolled) {
      const allActive = !diffCtx && !preview && appState.timetableView !== 'enrolled';
      btnViewAll.classList.toggle('active', allActive);
      btnViewAll.setAttribute('aria-pressed', String(allActive));
      btnViewEnrolled.classList.toggle('active', enrolledViewActive);
      btnViewEnrolled.setAttribute('aria-pressed', String(enrolledViewActive));
    }

    if (diffCtx) {
      const namesText = diffCtx.selected.map((p) => formatPlanLabel(p, diffCtx.selected)).join(' vs ');
      const baseText = formatPlanLabel(diffCtx.base, diffCtx.selected);
      viewBadge.textContent = `对比预览 ${namesText} · 基准 ${baseText} · 共有 ${diffCtx.commonCount} 门 · 差异 ${diffCtx.diffCount} 班`;
    } else if (preview) {
      const label = formatPlanLabel(preview, [preview], { full: true });
      viewBadge.textContent = appState.mode === 'round2'
        ? `二轮预览 ${label} · ${preview.total_count} 门 · ${preview.total_credits} 学分`
        : `预览 ${label} · ${preview.total_count} 门 · ${preview.total_credits} 学分 · 联合概率 ${preview.joint_percent}%`;
    } else if (enrolledViewActive) {
      const credits = Math.round(enrolledCourses.reduce((acc, c) => acc + Number(c.credits || 0), 0) * 10) / 10;
      viewBadge.textContent = `目前课表（已选 ${enrolledCourses.length} 门 · ${credits} 学分）`;
    } else {
      viewBadge.textContent = appState.mode === 'round2' ? '二轮 · 全部已导入课程' : '全部预导入课程';
    }
    const isPreviewing = Boolean(diffCtx || preview);
    viewBadge.classList.toggle('previewing', isPreviewing || enrolledViewActive);
    exitBtn.classList.toggle('hidden', !isPreviewing);
    openDiffBtn.classList.toggle('hidden', !diffCtx);
    const diffEnrolledBtn = document.getElementById('btn-diff-enrolled');
    if (diffEnrolledBtn) {
      diffEnrolledBtn.classList.toggle('hidden', Boolean(diffCtx) || !enrolledCourses.length || !appState.arrangements.length);
    }
    const enrolledLegend = document.getElementById('legend-enrolled');
    if (enrolledLegend) {
      enrolledLegend.classList.toggle('hidden', !enrolledCourses.length && appState.mode !== 'round2');
    }
    document.querySelectorAll('.diff-legend-item').forEach((el) => {
      el.classList.toggle('hidden', !diffCtx);
    });
    const diffCommonLbl = document.getElementById('diff-legend-common');
    const diffBaseLbl = document.getElementById('diff-legend-base');
    if (diffCommonLbl && diffBaseLbl) {
      const enrolledAsBase = Boolean(diffCtx?.base?.isEnrolledPlan);
      diffCommonLbl.textContent = enrolledAsBase ? '保持不变（共有）' : '各方案共有';
      diffBaseLbl.textContent = enrolledAsBase ? '仅目前课表（将退选）' : '基准方案独有';
    }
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
    const emptyTitle = document.getElementById('timetable-empty-title');
    const emptyImportSelectedBtn = document.getElementById('btn-empty-import-selected');
    if (enrolledViewActive && !visibleCourses.length) {
      if (emptyTitle) emptyTitle.textContent = '尚未导入目前课表';
      document.getElementById('timetable-empty-text').textContent = '点击下方「一键导入已选课表」同步教务当前已选课程，即可单独查看并与推荐方案做 Diff 对比。';
      document.getElementById('btn-empty-import').classList.add('hidden');
      emptyImportSelectedBtn?.classList.remove('hidden');
    } else {
      if (emptyTitle) emptyTitle.textContent = '课表暂空';
      document.getElementById('timetable-empty-text').textContent = visibleCourses.length
        ? '当前课程没有可显示的上课时间。' : '导入课程后，可在这里预览每周安排。';
      document.getElementById('btn-empty-import').classList.toggle('hidden', visibleCourses.length > 0);
      emptyImportSelectedBtn?.classList.toggle('hidden', visibleCourses.length > 0);
    }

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
          html += renderTimetableStack(cluster, d, kchCounts, diffCtx);
          continue;
        }
        const [ev] = cluster.events;
        const c = ev.course;
        const periodSpan = ev.end - ev.start + 1;
        const isSameKch = c.kch_id && kchCounts.get(c.kch_id) > 1;
        const prob = c.probability;
        const diffMeta = diffCtx?.metaByJxb.get(c.jxb_id);

        const cls = [
          'tt-card',
          `desire-${esc(c.desire || 'normal')}`,
          periodSpan === 1 ? 'is-short' : '',
          isSameKch ? 'is-same-kch' : '',
          diffMeta ? `is-diff-${esc(diffMeta.role)}` : '',
        ]
          .filter(Boolean)
          .join(' ');

        const badges = [];
        if (diffMeta) {
          badges.push(`<span class="mini-pill mini-diff-${esc(diffMeta.role)}" title="所属排列方案">${esc(diffMeta.label)}</span>`);
        }
        if (appState.mode === 'round2') {
          badges.push(seatBadgeMarkup(c, { showEnrolled: true }));
        } else {
          if (c.is_enrolled) {
            badges.push('<span class="mini-pill mini-enrolled" title="教务当前已选">已选</span>');
          }
          badges.push(`<span class="mini-pill ${pBadgeClass(prob?.p)}" title="选上概率">${pText(prob)}</span>`);
        }
        if (isSameKch) {
          badges.push('<span class="mini-pill mini-same" title="同课号候选">同课号</span>');
        }

        const suffixMatch = (c.jxbmc || '').match(/-\d+$/);
        const suffix = suffixMatch ? suffixMatch[0] : '';
        const seatLabel = appState.mode === 'round2'
          ? (c.is_enrolled ? '已选' : (isCourseFull(c) ? '已满' : `余${courseRemainingSeats(c) ?? '?'}`))
          : `选上概率${pText(prob)}`;

        html += `
          <button type="button" class="${cls}"
               data-jxb="${esc(c.jxb_id)}"
               style="--start:${ev.start - 1};--span:${periodSpan};"
               aria-label="${esc(c.jxbmc)}，${esc(c.teacher || '未知教师')}，${esc(ev.slot.raw)}，${esc(desireLabel(c.desire))}${diffMeta ? `，${esc(diffMeta.label)}` : ''}${isSameKch ? '，同课号候选' : ''}，${esc(seatLabel)}"
               title="${esc(c.jxbmc)} | ${esc(c.teacher)} | ${esc(ev.slot.raw)}">
            <span class="tt-card-title">${c.desire === 'must' ? '★ ' : ''}${esc(c.kcmc || c.jxbmc)}${esc(suffix)}</span>
            <span class="tt-card-meta">${esc(c.teacher || '未知教师')} · ${esc(ev.slot.week_label || '')}</span>
            <span class="tt-card-meta">${esc(c.campus || '')} ${c.breakdown ? `实${c.breakdown.total_real}/${capText(c.capacity)}` : `${courseEnrolledCount(c)}/${capText(c.capacity)}`}</span>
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
    const enrolledBadge = document.getElementById('badge-enrolled-count');
    if (enrolledBadge) enrolledBadge.textContent = String(getEnrolledCourses().length);
    document.getElementById('badge-pool-count').textContent = String(appState.courses.length);
    renderArrangementStrategy();
    renderArrangements();
    renderEnrolledTab();
    renderPool();
    renderRound2();
  }

  function renderEnrolledTab() {
    const summaryBar = document.getElementById('enrolled-summary-bar');
    const listBox = document.getElementById('enrolled-list');
    if (!summaryBar || !listBox) return;

    const enrolled = getEnrolledCourses();
    const isRound2 = appState.mode === 'round2';
    const totalCredits = Math.round(enrolled.reduce((acc, c) => acc + Number(c.credits || 0), 0) * 10) / 10;
    const syncTime = appState.selectedSyncedAt ? ` · 同步于 ${appState.selectedSyncedAt.slice(11, 19)}` : '';
    const viewingEnrolled = !appState.diffPreviewActive && !getActivePreviewPlan() && appState.timetableView === 'enrolled';

    summaryBar.innerHTML = `
      <div class="enrolled-summary-head">
        <div>
          <strong>目前课表（教务已选）</strong>
          <div class="muted">${enrolled.length} 门 · ${totalCredits} 学分${esc(syncTime)}</div>
        </div>
      </div>
      <div class="enrolled-summary-actions">
        <button type="button" class="btn btn-xs btn-secondary" data-enrolled-sync>↻ 同步已选</button>
        <button type="button" class="btn btn-xs ${viewingEnrolled ? 'btn-warning' : 'btn-secondary'}" data-enrolled-toggle-tt>
          ${viewingEnrolled ? '显示全部课表' : '仅看目前课表'}
        </button>
        <button type="button" class="btn btn-xs btn-primary" data-enrolled-diff ${enrolled.length && appState.arrangements.length ? '' : 'disabled'}>
          与方案 Diff
        </button>
      </div>
    `;

    if (!enrolled.length) {
      listBox.innerHTML = `
        <div class="empty-state">
          <strong>暂无已同步的目前课表</strong>
          点击上方「↻ 同步已选」一键导入教务中当前已选的全部课程，支持单独查看课表并与推荐方案进行 Diff 预览。
        </div>`;
      return;
    }

    listBox.innerHTML = enrolled
      .map((c) => {
        const pr = c.probability;
        const cur = courseEnrolledCount(c);
        const rightBadge = isRound2
          ? seatBadgeMarkup(c, { showEnrolled: true })
          : `<div style="display:flex;gap:4px;flex-wrap:wrap;justify-content:flex-end">
               <span class="mini-pill mini-enrolled">已选</span>
               <span class="mini-pill ${pBadgeClass(pr?.p)}">${pText(pr)}</span>
             </div>`;
        const metaLine = isRound2
          ? `教务已选 · 人数 ${cur}/${capText(c.capacity)}`
          : c.breakdown
            ? `实时 ${c.breakdown.total_real}/${capText(c.capacity)}（预${c.breakdown.preset_count} 培${c.breakdown.plan_count} 高${c.breakdown.senior_count} 其${c.breakdown.other_count}）`
            : `参考 ${c.ref_enrolled}/${capText(c.capacity)}（可点顶部刷新明细）`;
        return `
          <div class="pool-card desire-${esc(c.desire)}">
            <div class="pool-head">
              <div>
                <div class="pool-title">${esc(c.jxbmc)}</div>
                <div class="muted">${esc(c.kch_id)} · ${c.credits} 学分 · ${esc(c.teacher)} ${esc(c.teacher_title)} · ${esc(c.campus)}</div>
              </div>
              ${rightBadge}
            </div>
            <div class="pool-meta">
              <div>${esc((c.schedule_text || '未解析时间').replace(/\n/g, ' / '))}</div>
              <div>${esc(metaLine)}</div>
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

  function hasCrossStrategyOptions() {
    if (appState.mode === 'round2') return false;
    let nonEmpty = 0;
    for (const s of ROUND1_STRATEGIES) {
      if (getStrategyArrangements(s.key).length > 0) nonEmpty++;
    }
    return nonEmpty >= 2;
  }

  function renderArrCompareBar() {
    const bar = document.getElementById('arr-compare-bar');
    if (!bar) return;
    const enrolledPlan = buildEnrolledPlan();
    const canCross = hasCrossStrategyOptions();
    const selected = getSelectedDiffPlans();
    const canCompare = appState.arrangements.length >= 2
      || (Boolean(enrolledPlan) && appState.arrangements.length >= 1)
      || selected.length >= 1;
    if (!canCompare) {
      bar.classList.add('hidden');
      bar.innerHTML = '';
      return;
    }
    bar.classList.remove('hidden');
    if (selected.length === 0) {
      bar.classList.remove('is-active');
      const hasTwo = appState.arrangements.length >= 2;
      const hasThree = appState.arrangements.length >= 3;
      bar.innerHTML = `
        <span class="arr-compare-hint">多方案 Diff 对比</span>
        <div class="arr-compare-btns">
          ${enrolledPlan && appState.arrangements.length ? '<button type="button" class="btn btn-xs btn-secondary" data-diff-enrolled>对比目前课表</button>' : ''}
          ${canCross ? '<button type="button" class="btn btn-xs btn-secondary" data-diff-cross-strategies>跨3策略 #1</button>' : ''}
          ${hasTwo ? '<button type="button" class="btn btn-xs btn-ghost" data-quick-diff="2">#1 / #2</button>' : ''}
          ${hasThree ? '<button type="button" class="btn btn-xs btn-ghost" data-quick-diff="3">前 3 方案</button>' : ''}
        </div>
      `;
      return;
    }
    if (selected.length === 1) {
      bar.classList.add('is-active');
      const only = selected[0];
      const onlyLabel = formatPlanLabel(only, selected);
      bar.innerHTML = `
        <span class="arr-compare-hint">已选 <b>${esc(onlyLabel)}</b>，可继续在本策略或其他策略中点「+ 对比」</span>
        <div class="arr-compare-btns">
          ${enrolledPlan && !only.isEnrolledPlan ? '<button type="button" class="btn btn-xs btn-secondary" data-diff-enrolled>对比目前课表</button>' : ''}
          <button type="button" class="btn btn-xs btn-ghost" data-clear-diff>取消</button>
        </div>
      `;
      return;
    }
    bar.classList.add('is-active');
    const labelsText = selected.map((p) => formatPlanLabel(p, selected)).join('、');
    bar.innerHTML = `
      <span class="arr-compare-hint">对比 <b>${selected.length}</b> 个方案（${esc(labelsText)}）</span>
      <div class="arr-compare-btns">
        <button type="button" class="btn btn-xs btn-primary" data-open-diff>Diff 预览</button>
        <button type="button" class="btn btn-xs ${appState.diffPreviewActive ? 'btn-warning' : 'btn-secondary'}" data-toggle-tt-diff aria-pressed="${appState.diffPreviewActive}">
          ${appState.diffPreviewActive ? '退出课表对比' : '课表对比'}
        </button>
        <button type="button" class="btn btn-xs btn-ghost" data-clear-diff>清空</button>
      </div>
    `;
  }

  function toggleComparePlan(planId) {
    if (!planId) return;
    if (!appState.compareIds.length && appState.compareRanks.length) {
      appState.compareIds = getEffectiveCompareIds();
      appState.diffBaseId = getEffectiveDiffBaseId();
    }
    const idx = appState.compareIds.indexOf(planId);
    if (idx >= 0) {
      appState.compareIds.splice(idx, 1);
      if (appState.diffBaseId === planId) {
        appState.diffBaseId = appState.compareIds[0] ?? null;
      }
      if (appState.compareIds.length < 2 && appState.diffPreviewActive) {
        appState.diffPreviewActive = false;
      }
    } else {
      appState.compareIds.push(planId);
      if (!appState.diffBaseId || !appState.compareIds.includes(appState.diffBaseId)) {
        appState.diffBaseId = appState.compareIds[0];
      }
    }
    syncLegacyRankFields();
    renderTimetable();
    renderArrangements();
    if (document.getElementById('modal-arr-diff')?.open) {
      renderArrDiffModal();
    }
  }

  function toggleCompareRank(rank) {
    toggleComparePlan(makePlanId(activeStrategyKey(), rank));
  }

  function formatSignedDelta(delta, decimals = 1, suffix = '', invertGood = false) {
    if (Math.abs(delta) < 1e-6) return '';
    const sign = delta > 0 ? '+' : '−';
    const absText = decimals === 0 ? String(Math.round(Math.abs(delta))) : Math.abs(delta).toFixed(decimals);
    const isPositiveGood = invertGood ? delta < 0 : delta > 0;
    const cls = isPositiveGood ? 'good' : 'low';
    return `<span class="diff-delta ${cls}">${sign}${absText}${suffix}</span>`;
  }

  function planDiffKey(plan) {
    return plan?.diffId ?? plan?.rank;
  }

  function buildMultiArrangementDiff(selectedArrs, baseArr) {
    const poolByJxb = new Map(appState.courses.map((c) => [c.jxb_id, c]));
    const desireWeight = { must: 2, normal: 1, optional: 0 };
    const groupMap = new Map();

    for (const arr of selectedArrs) {
      const pKey = planDiffKey(arr);
      for (const rawCourse of arr.courses) {
        const enriched = poolByJxb.get(rawCourse.jxb_id) || rawCourse;
        const course = { ...enriched, probability: rawCourse.probability || enriched.probability };
        const key = course.kch_id ? `kch:${course.kch_id}` : `jxb:${course.jxb_id}`;
        if (!groupMap.has(key)) {
          groupMap.set(key, {
            key,
            kch_id: course.kch_id || '',
            kcmc: course.kcmc || course.jxbmc,
            credits: course.credits,
            desire: course.desire || 'normal',
            byRank: new Map(),
          });
        }
        const group = groupMap.get(key);
        if ((desireWeight[course.desire] ?? 1) > (desireWeight[group.desire] ?? 1)) {
          group.desire = course.desire;
        }
        group.byRank.set(pKey, course);
      }
    }

    const groups = [];
    let commonCount = 0;
    let swapCount = 0;
    let presenceCount = 0;

    for (const group of groupMap.values()) {
      const presentCount = group.byRank.size;
      const uniqueJxbs = new Set([...group.byRank.values()].map((c) => c.jxb_id));
      let kind = 'common';
      let order = 2;
      if (presentCount === selectedArrs.length && uniqueJxbs.size === 1) {
        kind = 'common';
        order = 2;
        commonCount++;
      } else if (presentCount === selectedArrs.length && uniqueJxbs.size > 1) {
        kind = 'swap';
        order = 0;
        swapCount++;
      } else {
        kind = uniqueJxbs.size > 1 ? 'swap_presence' : 'presence';
        order = 1;
        presenceCount++;
      }
      groups.push({ ...group, kind, order });
    }

    groups.sort((a, b) =>
      a.order - b.order
      || (desireWeight[b.desire] ?? 1) - (desireWeight[a.desire] ?? 1)
      || a.kch_id.localeCompare(b.kch_id)
    );

    const earlyCounts = new Map();
    for (const arr of selectedArrs) {
      const pKey = planDiffKey(arr);
      let count = 0;
      for (const rawCourse of arr.courses) {
        const enriched = poolByJxb.get(rawCourse.jxb_id) || rawCourse;
        count += countEarlyMorningSlots(enriched);
      }
      earlyCounts.set(pKey, count);
    }

    return {
      groups,
      commonCount,
      swapCount,
      presenceCount,
      earlyCounts,
      baseRank: baseArr.rank,
      baseKey: planDiffKey(baseArr),
    };
  }

  function openCrossStrategyDiff({ openDialog = true, previewOnTimetable = false } = {}) {
    if (appState.mode === 'round2') {
      openArrDiffModal(2);
      return;
    }
    const ids = [];
    for (const s of ROUND1_STRATEGIES) {
      const list = getStrategyArrangements(s.key);
      if (list.length) ids.push(makePlanId(s.key, list[0].rank));
    }
    if (ids.length < 2) {
      toast('至少需要 2 个策略方案才能跨策略对比', 'warn');
      return;
    }
    appState.compareIds = ids;
    appState.diffBaseId = ids[0];
    syncLegacyRankFields();
    if (previewOnTimetable) {
      appState.previewPlanId = null;
      appState.previewRank = null;
      appState.diffPreviewActive = true;
    }
    renderArrangements();
    renderTimetable();
    if (openDialog) {
      renderArrDiffModal();
      openModal('modal-arr-diff');
    }
  }

  function openEnrolledDiff(targetPlanIds = null, { openDialog = true, previewOnTimetable = false } = {}) {
    const enrolledPlan = buildEnrolledPlan();
    if (!enrolledPlan) {
      toast('尚未导入教务已选课表，请先点击「导入已选」', 'warn');
      return;
    }
    let targets = Array.isArray(targetPlanIds) && targetPlanIds.length
      ? targetPlanIds.filter((id) => id && id !== ENROLLED_PLAN_ID)
      : getSelectedDiffPlans().filter((p) => !p.isEnrolledPlan).map((p) => p.diffId);
    if (!targets.length && appState.arrangements.length) {
      targets = [makePlanId(activeStrategyKey(), appState.arrangements[0].rank)];
    }
    if (!targets.length) {
      toast('暂无可对比的推荐方案，请先导入候选课程', 'warn');
      return;
    }
    appState.compareIds = [ENROLLED_PLAN_ID, ...new Set(targets)];
    appState.diffBaseId = ENROLLED_PLAN_ID;
    syncLegacyRankFields();
    if (previewOnTimetable) {
      appState.previewPlanId = null;
      appState.previewRank = null;
      appState.diffPreviewActive = true;
    }
    renderArrangements();
    renderTimetable();
    if (openDialog) {
      renderArrDiffModal();
      openModal('modal-arr-diff');
    }
  }

  function openArrDiffModal(initialCount = 0) {
    const enrolledPlan = buildEnrolledPlan();
    const totalAvailable = appState.arrangements.length + (enrolledPlan ? 1 : 0);
    if (totalAvailable < 2) {
      toast('至少需要 2 个方案（或已选课表 + 推荐方案）才能对比差异', 'warn');
      return;
    }
    const existing = getSelectedDiffPlans();
    if (initialCount >= 2 || existing.length < 2) {
      const strat = activeStrategyKey();
      const targetCount = Math.max(2, initialCount || 2);
      const ids = appState.arrangements.slice(0, targetCount).map((a) => makePlanId(strat, a.rank));
      if (ids.length < 2 && enrolledPlan) {
        ids.unshift(ENROLLED_PLAN_ID);
      }
      appState.compareIds = ids;
      appState.diffBaseId = ids[0] ?? null;
      syncLegacyRankFields();
      renderArrangements();
      renderTimetable();
    }
    renderArrDiffModal();
    openModal('modal-arr-diff');
  }

  function renderArrDiffModal() {
    const body = document.getElementById('arr-diff-body');
    const summaryEl = document.getElementById('arr-diff-summary');
    const toTtBtn = document.getElementById('btn-diff-to-timetable');
    if (!body) return;

    const isRound2 = appState.mode === 'round2';
    const selected = getSelectedDiffPlans();
    const selectedIds = new Set(selected.map((p) => p.diffId));
    const enrolledPlan = buildEnrolledPlan();
    const base = selected.length >= 2 ? getDiffBaseArrangement(selected) : null;
    const baseId = base?.diffId ?? null;

    const renderPlanChip = (plan, { showStrategyPrefix = false } = {}) => {
      const active = selectedIds.has(plan.diffId);
      const isBase = active && baseId === plan.diffId;
      const chipText = plan.isEnrolledPlan
        ? `目前课表（已选）${isBase ? ' · 基准' : ''}`
        : `${showStrategyPrefix ? `${strategyMeta(plan.strategy).shortLabel} ` : ''}#${plan.rank}${isBase ? ' · 基准' : ''}`;
      const subText = isRound2
        ? `${plan.total_count}门 · ${plan.total_credits}学分`
        : plan.isEnrolledPlan
          ? `${plan.total_count}门 · ${plan.total_credits}学分`
          : `${plan.total_count}门 · ${plan.joint_percent.toFixed(0)}%`;
      const legacyAttr = !plan.isEnrolledPlan && plan.strategy === activeStrategyKey()
        ? ` data-diff-chip="${plan.rank}"`
        : '';
      return `
        <button type="button" class="diff-plan-chip ${plan.isEnrolledPlan ? 'is-enrolled-chip' : ''} ${active ? 'active' : ''}" data-diff-plan-id="${esc(plan.diffId)}"${legacyAttr} aria-pressed="${active}">
          <span>${esc(chipText)}</span>
          <small>${esc(subText)}</small>
        </button>
      `;
    };

    const enrolledRowHtml = `
      <div class="diff-strategy-row">
        <span class="diff-strategy-label">目前课表</span>
        <div class="diff-chip-row" role="group" aria-label="目前课表（已选）">
          ${enrolledPlan
            ? renderPlanChip(enrolledPlan)
            : '<span class="muted" style="padding-top:6px">尚未导入教务已选课表（导入后可在此勾选并与推荐方案 Diff）</span>'}
        </div>
      </div>
    `;

    let strategyGroupsHtml = '';
    if (isRound2) {
      const list = getStrategyArrangements('course_count');
      const selectedRanks = selected.filter((p) => !p.isEnrolledPlan).map((p) => p.rank);
      const maxChipRank = Math.max(12, ...selectedRanks);
      const chips = list
        .filter((a) => a.rank <= maxChipRank)
        .map((a) => renderPlanChip(wrapStrategyArrangement(a, 'course_count')))
        .join('');
      strategyGroupsHtml = `
        <div class="diff-strategy-row">
          <span class="diff-strategy-label">二轮推荐</span>
          <div class="diff-chip-row" role="group" aria-label="二轮推荐方案">${chips}</div>
        </div>
      `;
    } else {
      strategyGroupsHtml = ROUND1_STRATEGIES.map((strat) => {
        const list = getStrategyArrangements(strat.key);
        if (!list.length) return '';
        const selectedForStrat = selected.filter((p) => p.strategy === strat.key).map((p) => p.rank);
        const defaultLimit = strat.key === activeStrategyKey() ? 8 : 5;
        const maxChipRank = Math.max(defaultLimit, ...selectedForStrat);
        const chips = list
          .filter((a) => a.rank <= maxChipRank)
          .map((a) => renderPlanChip(wrapStrategyArrangement(a, strat.key)))
          .join('');
        return `
          <div class="diff-strategy-row">
            <span class="diff-strategy-label">${esc(strat.label)}</span>
            <div class="diff-chip-row" role="group" aria-label="${esc(strat.label)}方案">${chips}</div>
          </div>
        `;
      }).join('');
    }

    const presetsHtml = `
      <div class="diff-quick-presets">
        <span class="muted">快捷对比：</span>
        ${!isRound2 && hasCrossStrategyOptions()
          ? '<button type="button" class="btn btn-xs btn-secondary" data-diff-preset="cross3">跨 3 策略 #1</button>'
          : ''}
        ${enrolledPlan && appState.arrangements.length
          ? '<button type="button" class="btn btn-xs btn-secondary" data-diff-preset="enrolled-vs-top">目前课表 vs 当前 #1</button>'
          : ''}
        ${enrolledPlan && !isRound2 && hasCrossStrategyOptions()
          ? '<button type="button" class="btn btn-xs btn-ghost" data-diff-preset="enrolled-vs-cross3">目前课表 vs 跨 3 策略 #1</button>'
          : ''}
        ${appState.arrangements.length >= 3
          ? '<button type="button" class="btn btn-xs btn-ghost" data-diff-preset="top3">当前策略前 3</button>'
          : ''}
      </div>
    `;

    if (selected.length < 2) {
      summaryEl.textContent = `当前已选 ${selected.length} 个方案，请至少勾选 2 个方案。`;
      toTtBtn.disabled = true;
      body.innerHTML = `
        <div class="diff-controls">
          ${presetsHtml}
          <div class="diff-strategy-groups">
            ${enrolledRowHtml}
            ${strategyGroupsHtml}
          </div>
        </div>
        <div class="empty-state">请在上方至少点选 <strong>2 个方案</strong>（可跨推荐策略，也可包含「目前课表」）以生成 Diff 对比预览。</div>
      `;
      return;
    }

    toTtBtn.disabled = false;
    const diff = buildMultiArrangementDiff(selected, base);
    const baseKey = planDiffKey(base);
    const baseEarly = diff.earlyCounts.get(baseKey) || 0;
    const baseShortLabel = formatPlanLabel(base, selected);

    summaryEl.textContent = `对比 ${selected.length} 个方案（基准 ${baseShortLabel}）· 同课号换班 ${diff.swapCount} 门 · 增减 ${diff.presenceCount} 门 · 完全一致 ${diff.commonCount} 门`;

    const baseOptions = selected
      .map((p) => {
        const lbl = formatPlanLabel(p, selected, { full: true });
        return `<option value="${esc(p.diffId)}" ${p.diffId === base.diffId ? 'selected' : ''}>${esc(lbl)}（${p.total_count} 门 · ${isRound2 ? `${p.total_credits} 学分` : `${p.joint_percent.toFixed(1)}%`}）</option>`;
      })
      .join('');

    const planHeadCols = selected.map((plan) => {
      const isBase = plan.diffId === base.diffId;
      const badgeText = plan.isEnrolledPlan ? '目前' : `#${plan.rank}`;
      const titleText = formatPlanLabel(plan, selected, { full: true });
      const stratTag = !plan.isEnrolledPlan && !isRound2 && isCrossStrategySelection(selected)
        ? `<span class="mini-pill mini-same">${esc(strategyMeta(plan.strategy).label)}</span>`
        : plan.isEnrolledPlan
          ? '<span class="mini-pill mini-enrolled">教务已选</span>'
          : '';
      return `
        <th scope="col" class="${isBase ? 'is-base-col' : ''}">
          <div class="diff-col-head">
            <span class="rank-num">${esc(badgeText)}</span>
            <div>
              <div>${esc(titleText)} ${stratTag} ${isBase ? '<span class="mini-pill mini-diff-base">基准</span>' : ''}</div>
              <div class="muted">${plan.total_count} 门 · ${plan.total_credits} 学分</div>
            </div>
          </div>
        </th>
      `;
    }).join('');

    const probMetricRows = isRound2 ? '' : `
      <tr>
        <th scope="row">联合选上概率</th>
        ${selected.map((p) => {
          const isBase = p.diffId === base.diffId;
          const dJoint = isBase ? '' : formatSignedDelta(p.joint_percent - base.joint_percent, 1, '%');
          return `<td class="${isBase ? 'is-base-col' : ''}"><b>${p.joint_percent.toFixed(1)}%</b> ${dJoint}</td>`;
        }).join('')}
      </tr>
      <tr>
        <th scope="row">预计选中 / 稳选</th>
        ${selected.map((p) => {
          const isBase = p.diffId === base.diffId;
          const dExp = isBase ? '' : formatSignedDelta(p.expected_courses - base.expected_courses, 2, ' 门');
          return `<td class="${isBase ? 'is-base-col' : ''}">预计 <b>${p.expected_courses.toFixed(2)}</b> 门 ${dExp}<div class="muted">稳选（≥${appState.stableProbabilityPercent}%）${p.stable_count} 门</div></td>`;
        }).join('')}
      </tr>
    `;

    const metricRows = `
      <tr>
        <th scope="row">门数 / 总学分</th>
        ${selected.map((p) => {
          const isBase = p.diffId === base.diffId;
          const dCount = isBase ? '' : formatSignedDelta(p.total_count - base.total_count, 0, ' 门');
          const dCred = isBase ? '' : formatSignedDelta(p.total_credits - base.total_credits, 1, ' 学分');
          return `<td class="${isBase ? 'is-base-col' : ''}"><b>${p.total_count} 门 · ${p.total_credits} 学分</b> ${dCount} ${dCred}</td>`;
        }).join('')}
      </tr>
      ${probMetricRows}
      <tr>
        <th scope="row">想要程度构成</th>
        ${selected.map((p) => {
          const isBase = p.diffId === base.diffId;
          const dMust = isBase ? '' : formatSignedDelta(p.must_count - base.must_count, 0, ' 特想');
          return `<td class="${isBase ? 'is-base-col' : ''}">★特想 <b>${p.must_count}</b> · 一般 ${p.normal_count}${p.optional_count ? ` · 可丢 ${p.optional_count}` : ''} ${dMust}</td>`;
        }).join('')}
      </tr>
      <tr>
        <th scope="row">早八时段（1–2节）</th>
        ${selected.map((p) => {
          const isBase = p.diffId === base.diffId;
          const ec = diff.earlyCounts.get(planDiffKey(p)) || 0;
          const dEarly = isBase ? '' : formatSignedDelta(ec - baseEarly, 0, ' 次', true);
          return `<td class="${isBase ? 'is-base-col' : ''}"><span class="mini-pill ${ec === 0 ? 'mini-p-high' : 'mini-p-mid'}">${ec === 0 ? '无早八' : `${ec} 次早八`}</span> ${dEarly}</td>`;
        }).join('')}
      </tr>
      <tr>
        <th scope="row">快捷操作</th>
        ${selected.map((p) => {
          const isBase = p.diffId === base.diffId;
          const lbl = formatPlanLabel(p, selected);
          if (p.isEnrolledPlan) {
            return `
              <td class="${isBase ? 'is-base-col' : ''}">
                <div class="diff-col-actions">
                  <button type="button" class="btn btn-xs btn-secondary" data-diff-view-enrolled>查看目前课表</button>
                </div>
              </td>
            `;
          }
          return `
            <td class="${isBase ? 'is-base-col' : ''}">
              <div class="diff-col-actions">
                <button type="button" class="btn btn-xs btn-secondary" data-diff-single-preview="${esc(p.diffId)}">预览 ${esc(lbl)}</button>
                ${isRound2
                  ? `<button type="button" class="btn btn-xs btn-primary" data-diff-grab="${p.rank}">定时抢课 #${p.rank}</button>`
                  : `<button type="button" class="btn btn-xs btn-primary" data-diff-apply="${esc(p.diffId)}">选取 ${esc(lbl)}</button>`}
              </div>
            </td>
          `;
        }).join('')}
      </tr>
    `;

    const visibleGroups = appState.diffOnlyChanges
      ? diff.groups.filter((g) => g.kind !== 'common')
      : diff.groups;

    const kindBadge = (kind) => {
      if (kind === 'swap') return '<span class="mini-pill mini-same">⇄ 同课号换班</span>';
      if (kind === 'swap_presence') return '<span class="mini-pill mini-conflict">⇄ 换班且增减</span>';
      if (kind === 'presence') return '<span class="mini-pill mini-p-mid">± 方案增减</span>';
      return '<span class="mini-pill mini-p-high">✓ 各方案一致</span>';
    };

    const courseTag = (c) => isRound2
      ? seatBadgeMarkup(c, { showEnrolled: true })
      : `<span class="mini-pill ${pBadgeClass(c.probability?.p)}">${pText(c.probability)}</span>`;

    const courseRows = visibleGroups.length
      ? visibleGroups.map((group) => {
          const baseCourse = group.byRank.get(baseKey) || null;
          const cells = selected.map((plan) => {
            const pKey = planDiffKey(plan);
            const c = group.byRank.get(pKey) || null;
            const isBase = plan.diffId === base.diffId;
            const schedText = c ? (c.schedule_text || '').replace(/\n/g, ' / ') : '';

            if (isBase) {
              if (!c) {
                return `<td class="is-base-col diff-cell-empty"><span class="muted">— 基准未选</span></td>`;
              }
              return `
                <td class="is-base-col diff-cell-base">
                  <div class="diff-cell-title"><b>${esc(c.jxbmc)}</b> ${courseTag(c)}</div>
                  <div class="muted">${esc(c.teacher || '未知教师')} · ${esc(schedText || '未标注时间')}</div>
                </td>
              `;
            }

            if (!c && !baseCourse) {
              return `<td class="diff-cell-empty"><span class="muted">— 未选</span></td>`;
            }
            if (!c && baseCourse) {
              return `
                <td class="diff-cell-drop">
                  <div><span class="diff-badge drop">− 移出</span></div>
                  <div class="muted">${base.isEnrolledPlan ? '将退选' : '移出'} ${esc(baseCourse.jxbmc)}</div>
                </td>
              `;
            }
            if (c && !baseCourse) {
              return `
                <td class="diff-cell-add">
                  <div class="diff-cell-title"><span class="diff-badge add">+ 新增</span> <b>${esc(c.jxbmc)}</b> ${courseTag(c)}</div>
                  <div class="muted">${esc(c.teacher || '未知教师')} · ${esc(schedText || '未标注时间')}</div>
                </td>
              `;
            }
            if (c.jxb_id === baseCourse.jxb_id) {
              return `
                <td class="diff-cell-same">
                  <div><span class="diff-badge same">= 一致</span> <span class="muted">${esc(c.jxbmc)}</span></div>
                </td>
              `;
            }

            // Same course code, swapped teaching class!
            const teacherChanged = (c.teacher || '') !== (baseCourse.teacher || '');
            const timeChanged = (c.schedule_text || '') !== (baseCourse.schedule_text || '');
            const pDelta = !isRound2 && c.probability?.p != null && baseCourse.probability?.p != null
              ? formatSignedDelta(c.probability.p_percent - baseCourse.probability.p_percent, 0, '%')
              : '';
            return `
              <td class="diff-cell-swap">
                <div class="diff-cell-title">
                  <span class="diff-badge swap">⇄ 换班</span>
                  <b>${esc(c.jxbmc)}</b>
                  ${courseTag(c)}
                  ${pDelta}
                </div>
                <div class="${teacherChanged ? 'diff-changed-field' : 'muted'}">${teacherChanged ? '教师变更：' : ''}${esc(c.teacher || '未知教师')}</div>
                <div class="${timeChanged ? 'diff-changed-field' : 'muted'}">${esc(schedText || '未标注时间')}</div>
              </td>
            `;
          }).join('');

          return `
            <tr class="diff-course-tr kind-${esc(group.kind)}">
              <th scope="row">
                <div class="diff-course-head">
                  <span class="desire-pill ${esc(group.desire)}">${esc(desireLabel(group.desire))}</span>
                  <b>${esc(group.kcmc)}</b>
                </div>
                <div class="muted">${esc(group.kch_id || '无课程号')} · ${group.credits} 学分</div>
                <div style="margin-top:4px">${kindBadge(group.kind)}</div>
              </th>
              ${cells}
            </tr>
          `;
        }).join('')
      : `<tr><td colspan="${selected.length + 1}" class="empty-state">所选排列方案的课程与教学班完全一致，无差异项。</td></tr>`;

    body.innerHTML = `
      <div class="diff-controls">
        ${presetsHtml}
        <div class="diff-strategy-groups">
          ${enrolledRowHtml}
          ${strategyGroupsHtml}
        </div>
        <div class="diff-toolbar-options">
          <label class="inline-field" for="arr-diff-base">
            对比基准：
            <select id="arr-diff-base" class="select">${baseOptions}</select>
          </label>
          <label class="checkbox-inline" for="arr-diff-only-changes">
            <input id="arr-diff-only-changes" type="checkbox" ${appState.diffOnlyChanges ? 'checked' : ''} />
            仅看差异课程（隐藏 ${diff.commonCount} 门一致课程）
          </label>
        </div>
      </div>

      <div class="diff-section">
        <h2>核心指标对比</h2>
        <div class="import-results">
          <table class="imp-table diff-table diff-metrics-table">
            <thead>
              <tr>
                <th scope="col">指标维度</th>
                ${planHeadCols}
              </tr>
            </thead>
            <tbody>${metricRows}</tbody>
          </table>
        </div>
      </div>

      <div class="diff-section">
        <h2>课程与教学班 Diff 明细</h2>
        <div class="import-results">
          <table class="imp-table diff-table diff-courses-table">
            <thead>
              <tr>
                <th scope="col">课程 / 差异类型</th>
                ${planHeadCols}
              </tr>
            </thead>
            <tbody>${courseRows}</tbody>
          </table>
        </div>
      </div>
    `;
  }

  function renderArrangements() {
    renderArrCompareBar();
    const box = document.getElementById('arrangements-list');
    const isRound2 = appState.mode === 'round2';
    if (!appState.courses.length) {
      box.innerHTML = `<div class="empty-state"><span class="plan-icon" aria-hidden="true"><i></i><i></i><i></i></span><strong>暂无排列建议</strong>${
        isRound2 ? '请先导入全部已选课程，再搜索添加未满候选课。' : '导入课程后自动生成选课方案。'
      }</div>`;
      return;
    }
    if (!appState.arrangements.length) {
      box.innerHTML = `<div class="empty-state">${
        isRound2 ? '当前没有可选的未满课程组合，请检查课表余量或导入未满课程。' : '未能生成有效排列，请检查课程时间格式。'
      }</div>`;
      return;
    }

    const stableStrategy = !isRound2 && appState.arrangementStrategy === 'stable_courses';
    const activeStrat = activeStrategyKey();
    const compareIdSet = new Set(getEffectiveCompareIds());
    const previewPlan = getActivePreviewPlan();
    const canCompareAny = appState.arrangements.length >= 2 || getEnrolledCourses().length > 0 || hasCrossStrategyOptions();
    box.innerHTML = appState.arrangements
      .map((arr) => {
        const planId = makePlanId(activeStrat, arr.rank);
        const isPreview = !appState.diffPreviewActive && previewPlan?.diffId === planId;
        const isCompared = compareIdSet.has(planId);
        const pCls = arr.joint_probability >= 0.6 ? 'good' : arr.joint_probability >= 0.25 ? 'mid' : 'low';
        const jointMetric = `<span class="metric-tag ${pCls}" title="所有课程联合选上概率 Π(p)">联合概率 ${arr.joint_percent.toFixed(1)}%</span>`;
        const headlineMetric = isRound2
          ? `<span class="metric-tag good">可选 ${arr.total_count} 门</span>`
          : stableStrategy
            ? `<span class="metric-tag good">≥ ${appState.stableProbabilityPercent}% · ${arr.stable_count} 门</span>`
            : jointMetric;
        const rowsHtml = arr.courses
          .map((c) => {
            const pr = c.probability;
            const rightBadge = isRound2
              ? seatBadgeMarkup(c, { showEnrolled: true })
              : `<span class="mini-pill ${pBadgeClass(pr?.p)}">${pText(pr)}</span>`;
            return `
              <div class="arr-course-row">
                <span class="desire-pill ${esc(c.desire)}">${esc(desireLabel(c.desire))}</span>
                <span class="arr-course-name" title="${esc(c.jxbmc)} (${esc(c.teacher)})">${esc(c.jxbmc)}</span>
                <span class="muted">${esc(c.teacher)}</span>
                ${rightBadge}
              </div>
            `;
          })
          .join('');

        const extraMetrics = isRound2
          ? ''
          : `${stableStrategy
              ? `${jointMetric}<span class="metric-tag" title="方案内各门课估算概率之和">预计选中 ${arr.expected_courses.toFixed(2)} 门</span>`
              : `<span class="metric-tag" title="排列内课程平均概率">均概率 ${arr.avg_percent.toFixed(1)}%</span>`}
             ${arr.has_unfetched ? `<span class="metric-tag mid">含未采集明细</span>` : ''}`;

        return `
          <div class="arr-card ${isPreview ? 'active-preview' : ''} ${isCompared ? 'is-compared' : ''}">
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
              ${extraMetrics}
            </div>
            <div class="arr-courses">${rowsHtml}</div>
            <div class="arr-actions">
              ${canCompareAny ? `
                <button type="button" class="btn btn-xs ${isCompared ? 'btn-compare-on' : 'btn-ghost'} btn-arr-compare" data-rank="${arr.rank}" data-plan-id="${esc(planId)}" aria-pressed="${isCompared}">
                  ${isCompared ? '✓ 对比中' : '+ 对比'}
                </button>
              ` : ''}
              <button class="btn btn-xs btn-secondary btn-arr-preview" data-rank="${arr.rank}" data-plan-id="${esc(planId)}" aria-pressed="${isPreview}">
                ${isPreview ? '正在预览' : '预览课表'}
              </button>
              ${isRound2
                ? `<button class="btn btn-xs btn-primary btn-arr-grab" data-rank="${arr.rank}">定时抢课</button>`
                : `<button class="btn btn-xs btn-primary btn-arr-apply" data-rank="${arr.rank}" data-plan-id="${esc(planId)}">一键选取</button>`}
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
    const isRound2 = appState.mode === 'round2';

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
        const cur = courseEnrolledCount(c);
        const rem = courseRemainingSeats(c);
        const bdLine = isRound2
          ? (c.is_enrolled
              ? `教务已选 · 人数 ${cur}/${capText(c.capacity)}`
              : `人数 ${cur}/${capText(c.capacity)}${rem === null ? '（容量待补全）' : rem > 0 ? `（余 ${rem}）` : rem < 0 ? `（超容 ${Math.abs(rem)}）` : '（已满）'}`)
          : bd
            ? `实时 ${bd.total_real}/${capText(c.capacity)}（预${bd.preset_count} 培${bd.plan_count} 高${bd.senior_count} 其${bd.other_count}）`
            : `列表参考 ${c.ref_enrolled}/${capText(c.capacity)}（未采集明细）`;
        const headBadge = isRound2
          ? seatBadgeMarkup(c, { showEnrolled: true })
          : `<div style="display:flex;gap:4px;flex-wrap:wrap;justify-content:flex-end">
               ${c.is_enrolled ? '<span class="mini-pill mini-enrolled">已选</span>' : ''}
               <span class="mini-pill ${pBadgeClass(pr?.p)}">${pText(pr)}</span>
             </div>`;

        return `
          <div class="pool-card desire-${esc(c.desire)}">
            <div class="pool-head">
              <div>
                <div class="pool-title">${esc(c.jxbmc)}</div>
                <div class="muted">${esc(c.kch_id)} · ${c.credits} 学分 · ${esc(c.teacher)} ${esc(c.teacher_title)} · ${esc(c.campus)}</div>
              </div>
              ${headBadge}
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
      box.innerHTML = `<div class="empty-state">暂无已导入课程，请先导入已选课程和未满候选课。</div>`;
      return;
    }

    const sorted = [...appState.courses].sort((a, b) => {
      if (Boolean(a.is_enrolled) !== Boolean(b.is_enrolled)) return a.is_enrolled ? -1 : 1;
      if (a.is_enrolled && b.is_enrolled) return 0;
      const hasCapA = (a.capacity || 0) > 0;
      const hasCapB = (b.capacity || 0) > 0;
      if (hasCapA !== hasCapB) return hasCapA ? -1 : 1;
      if (!hasCapA) return 0;
      const remA = a.capacity - (a.breakdown ? a.breakdown.total_real : a.ref_enrolled || 0);
      const remB = b.capacity - (b.breakdown ? b.breakdown.total_real : b.ref_enrolled || 0);
      return remB - remA;
    });

    box.innerHTML = sorted
      .map((c) => {
        const cur = courseEnrolledCount(c);
        const hasCap = (c.capacity || 0) > 0;
        const rem = hasCap ? c.capacity - cur : null;
        const tagCls = c.is_enrolled ? 'good' : !hasCap ? 'mid' : rem > 0 ? 'good' : 'low';
        const remText = c.is_enrolled
          ? '已选'
          : !hasCap ? '容量待补全' : rem < 0 ? `超容 ${Math.abs(rem)}` : rem === 0 ? '已满' : `余 ${rem}`;
        return `
          <div class="pool-card desire-${esc(c.desire)}">
            <div class="pool-head">
              <div>
                <div class="pool-title">${esc(c.jxbmc)}</div>
                <div class="muted">${esc(c.kch_id)} · ${esc(c.teacher)} · ${esc(c.campus)}</div>
              </div>
              <span class="metric-tag ${tagCls}">${remText}</span>
            </div>
            <div class="pool-meta">
              <div>${esc((c.schedule_text || '').replace(/\n/g, ' / '))}</div>
              <div>人数：${cur} / ${capText(c.capacity)} ${c.is_enrolled ? '（教务已选）' : c.breakdown ? '（实时统计）' : '（实时余量）'}</div>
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
    const isRound2 = appState.mode === 'round2';
    document.getElementById('detail-title').textContent = `${c.jxbmc} (${c.kch_id})`;

    const tiersHtml = bd
      ? `<div class="tier-grid">
          <div class="tier-item ${bd.my_tier.includes('预置') ? 'mine' : ''}"><span>预置已选人数</span><b>${bd.preset_count}</b></div>
          <div class="tier-item ${bd.my_tier.includes('培养方案') ? 'mine' : ''}"><span>培养方案已选人数</span><b>${bd.plan_count}</b></div>
          <div class="tier-item ${bd.my_tier.includes('高年级') ? 'mine' : ''}"><span>高年级已选人数</span><b>${bd.senior_count}</b></div>
          <div class="tier-item ${bd.my_tier.includes('其他') ? 'mine' : ''}"><span>其他已选人数</span><b>${bd.other_count}</b></div>
        </div>
        <div class="muted" style="margin-top:6px">已选总计：<b>${bd.total_real}</b> / 总名额 <b>${c.capacity > 0 ? c.capacity : '待补全'}</b> ${bd.my_tier ? `· 明细档位 ★${esc(bd.my_tier)}` : ''}</div>`
      : `<div class="muted">尚未采集该教学班的人数明细，请点击顶部“↻ 刷新明细”。</div>`;

    const cur = courseEnrolledCount(c);
    const rem = courseRemainingSeats(c);
    const quotaBoxHtml = isRound2
      ? `<div class="breakdown-box">
           <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
             <b>二轮实时名额状态</b>
             ${seatBadgeMarkup(c, { showEnrolled: true })}
           </div>
           <div class="muted" style="margin-top:6px">
             当前人数：<b>${cur}</b> / 课容量 <b>${c.capacity > 0 ? c.capacity : '待补全'}</b>
             ${c.is_enrolled
               ? ' · 该教学班已在当前教务已选课表中'
               : (rem !== null ? ` · 剩余名额 <b>${Math.max(0, rem)}</b>` : '')}
           </div>
         </div>`
      : `<div class="breakdown-box">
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
         </div>`;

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

      ${quotaBoxHtml}

      <div>
        <h2 class="detail-subheading">冲突课程（含同课号）</h2>
        ${conflictHtml}
      </div>
    `;

    if (!isRound2) {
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
    }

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
      ? `实${bd.total_real}/${capText(course.capacity)}<br/><span class="muted">预${bd.preset_count} 培${bd.plan_count} 高${bd.senior_count} 其${bd.other_count}</span>`
      : `参考 ${courseEnrolledCount(course)}/${capText(course.capacity)}`;
  }

  function importProbabilityMarkup(course, saved) {
    const storedOverride = saved?.probability?.tier && saved.probability.tier !== 'plan';
    const probability = storedOverride ? saved.probability : course.probability;
    return `<span class="mini-pill ${pBadgeClass(probability?.p)}">${pText(probability)}</span>`;
  }

  function renderImportCandidates(
    containerId,
    list,
    checkPrefix,
    { preserveSelection = false, excludeEarlyMorning = false, reduceConflicts = false, hideFull = false } = {}
  ) {
    const box = document.getElementById(containerId);
    const isRound2 = appState.mode === 'round2';
    if (!box._selectionState || !preserveSelection) {
      box._selectionState = new Map();
    } else {
      box.querySelectorAll(`.${checkPrefix}-chk`).forEach((checkbox) => {
        const idx = Number(checkbox.dataset.idx);
        const item = list[idx];
        if (!item?.jxb_id) return;
        box._selectionState.set(item.jxb_id, {
          checked: checkbox.checked,
          desire: checkbox.closest('tr').querySelector('select').value,
        });
      });
    }

    const emptyStats = {
      totalCount: 0,
      visibleCount: 0,
      hiddenEarlyCount: 0,
      ...(hideFull ? { hiddenFullCount: 0 } : {}),
      noConflictCount: 0,
      conflictCount: 0,
    };

    if (!list.length) {
      box.innerHTML = `<div class="empty-state">暂无可导入的教学班数据。</div>`;
      updateImportSelectedCount();
      return emptyStats;
    }

    const selectionState = box._selectionState;
    const defaultDesire = document.getElementById(
      checkPrefix === 'live' ? 'imp-batch-desire' : 'scan-batch-desire'
    )?.value || 'normal';
    const existingCourses = new Map(appState.courses.map((c) => [c.jxb_id, c]));
    const hasPoolCourses = appState.courses.length > 0;

    const entries = list.map((c, idx) => {
      const saved = existingCourses.get(c.jxb_id);
      const enrolled = Boolean(c.is_enrolled || saved?.is_enrolled);
      const fullBlocked = isRound2 && !enrolled && isCourseFull(c);
      return {
        course: c,
        idx,
        enrolled,
        fullBlocked,
        early8: hasEarlyMorning(c),
        conflict: analyzeCandidateConflicts(c, appState.courses),
      };
    });

    for (const entry of entries) {
      if ((excludeEarlyMorning && entry.early8) || (hideFull && entry.fullBlocked) || entry.fullBlocked) {
        if (selectionState.has(entry.course.jxb_id)) {
          selectionState.set(entry.course.jxb_id, {
            ...selectionState.get(entry.course.jxb_id),
            checked: false,
          });
        }
      }
    }

    const afterEarly = excludeEarlyMorning ? entries.filter((e) => !e.early8) : entries;
    const hiddenEarlyCount = entries.length - afterEarly.length;
    const visible = hideFull ? afterEarly.filter((e) => !e.fullBlocked) : afterEarly;
    const hiddenFullCount = afterEarly.length - visible.length;

    if (!visible.length) {
      const reasons = [];
      if (hiddenFullCount > 0) reasons.push(`${hiddenFullCount} 个已满教学班被隐藏`);
      if (hiddenEarlyCount > 0) reasons.push(`${hiddenEarlyCount} 个早八班被一键排除`);
      box.innerHTML = `<div class="empty-state">当前共 ${entries.length} 个结果（${reasons.join('，') || '均已被过滤'}）。可调整筛选项或继续搜索更多课程。</div>`;
      updateImportSelectedCount();
      return {
        totalCount: entries.length,
        visibleCount: 0,
        hiddenEarlyCount,
        ...(hideFull ? { hiddenFullCount } : {}),
        noConflictCount: 0,
        conflictCount: 0,
      };
    }

    const renderRow = (entry) => {
      const { course: c, idx, early8, conflict, enrolled, fullBlocked } = entry;
      const saved = existingCourses.get(c.jxb_id);
      const selection = selectionState.get(c.jxb_id);
      const desire = selection?.desire || saved?.desire || defaultDesire;
      const conflictNames = conflict.conflicts.map((x) => x.jxbmc).join('、');

      let conflictBadgeHtml = '';
      if (conflict.count > 0) {
        conflictBadgeHtml = `
          <div class="imp-conflict-line">
            <span class="mini-pill mini-conflict" title="与已导入课程时间冲突：${esc(conflictNames)}">⚡冲突 ${conflict.count} 门</span>
            <span class="muted imp-conflict-names" title="${esc(conflictNames)}">${esc(conflictNames)}</span>
          </div>`;
      } else if (reduceConflicts && hasPoolCourses) {
        conflictBadgeHtml = `<div class="imp-conflict-line"><span class="mini-pill mini-p-high">✓ 无冲突</span></div>`;
      }

      const rowClasses = [
        conflict.count > 0 ? 'has-time-conflict' : '',
        fullBlocked ? 'is-full-disabled' : '',
      ].filter(Boolean).join(' ');

      const sixthCellHtml = isRound2
        ? (fullBlocked
            ? '<span class="mini-pill mini-conflict">已满 · 不可导入</span>'
            : seatBadgeMarkup({ ...c, is_enrolled: enrolled }, { showEnrolled: enrolled }))
        : importProbabilityMarkup(c, saved);

      const titleTag = saved
        ? '<span class="mini-pill mini-p-high">已在课表</span>'
        : conflict.hasSameKch
          ? '<span class="mini-pill mini-same">同课号候选</span>'
          : '';

      return `
        <tr data-idx="${idx}" data-jxb="${esc(c.jxb_id)}" class="${rowClasses}">
          <td><input type="checkbox" class="${checkPrefix}-chk" data-idx="${idx}" aria-label="选择 ${esc(c.jxbmc)}" ${selection?.checked && !fullBlocked ? 'checked' : ''} ${fullBlocked ? 'disabled title="二轮仅允许导入未满教学班"' : ''} /></td>
          <td>
            <div class="imp-class-title">
              <b>${esc(c.jxbmc)}</b>
              ${titleTag}
            </div>
            <div class="muted">${esc(c.kch_id)} · ${c.credits} 学分</div>
          </td>
          <td>${esc(c.teacher)}<div class="muted">${esc(c.teacher_title)}</div></td>
          <td>
            <div>${esc((c.schedule_text || '').replace(/\n/g, ' / '))}${early8 ? ' <span class="mini-pill mini-p-mid" title="含早上第 1–2 节">早八</span>' : ''}</div>
            <div class="muted">${esc(c.campus)}</div>
            ${conflictBadgeHtml}
          </td>
          <td class="imp-breakdown">${importBreakdownMarkup({ ...c, is_enrolled: enrolled })}</td>
          <td class="imp-probability">${sixthCellHtml}</td>
          <td>
            <select class="select ${checkPrefix}-desire" data-idx="${idx}" aria-label="${esc(c.jxbmc)} 的想要程度" ${fullBlocked ? 'disabled' : ''}>
              <option value="must" ${desire === 'must' ? 'selected' : ''}>特别想要</option>
              <option value="normal" ${desire === 'normal' ? 'selected' : ''}>一般</option>
              <option value="optional" ${desire === 'optional' ? 'selected' : ''}>可灵活丢弃</option>
            </select>
          </td>
        </tr>
      `;
    };

    let tbodyHtml = '';
    let noConflictCount = 0;
    let conflictCount = 0;

    if (reduceConflicts) {
      const noConflict = visible.filter((e) => e.conflict.count === 0);
      const withConflict = visible
        .filter((e) => e.conflict.count > 0)
        .sort((a, b) =>
          a.conflict.count - b.conflict.count
          || a.conflict.overlapUnits - b.conflict.overlapUnits
          || a.idx - b.idx
        );
      noConflictCount = noConflict.length;
      conflictCount = withConflict.length;

      tbodyHtml += noConflict.map(renderRow).join('');
      if (withConflict.length > 0) {
        const dividerText = noConflict.length > 0
          ? `以下 ${withConflict.length} 个教学班与当前课表存在时间冲突 · 按冲突由少到多排序`
          : `暂无无冲突教学班 · 以下 ${withConflict.length} 个教学班按冲突由少到多排序`;
        tbodyHtml += `
          <tr class="imp-divider-row">
            <td colspan="7">
              <div class="imp-conflict-divider" role="separator">
                <span>${esc(dividerText)}</span>
              </div>
            </td>
          </tr>
        `;
        tbodyHtml += withConflict.map(renderRow).join('');
      }
    } else {
      noConflictCount = visible.filter((e) => e.conflict.count === 0).length;
      conflictCount = visible.length - noConflictCount;
      tbodyHtml = visible.map(renderRow).join('');
    }

    box.innerHTML = `
      <table class="imp-table">
        <thead>
          <tr>
            <th scope="col">选择</th>
            <th scope="col">教学班 / 课程号</th>
            <th scope="col">教师</th>
            <th scope="col">上课时间 / 校区</th>
            <th scope="col">${isRound2 ? '人数 / 容量' : '实时人数明细'}</th>
            <th scope="col">${isRound2 ? '剩余名额' : '选上概率'}</th>
            <th scope="col">想要程度</th>
          </tr>
        </thead>
        <tbody>${tbodyHtml}</tbody>
      </table>
    `;
    updateImportSelectedCount();
    return {
      totalCount: entries.length,
      visibleCount: visible.length,
      hiddenEarlyCount,
      ...(hideFull ? { hiddenFullCount } : {}),
      noConflictCount,
      conflictCount,
    };
  }

  function renderLiveSearchCandidates({ preserveSelection = true } = {}) {
    const excludeEarlyMorning = Boolean(document.getElementById('imp-exclude-early8')?.checked);
    const reduceConflicts = Boolean(document.getElementById('imp-reduce-conflict')?.checked);
    const hideFull = appState.mode === 'round2' && Boolean(document.getElementById('imp-hide-full')?.checked);
    return renderImportCandidates('imp-live-results', appState.liveCandidates, 'live', {
      preserveSelection,
      excludeEarlyMorning,
      reduceConflicts,
      hideFull,
    });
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
    const count = document.querySelectorAll(`.${prefix}-chk:checked:not(:disabled)`).length;
    const total = document.querySelectorAll(`.${prefix}-chk:not(:disabled)`).length;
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
    const hideFullInput = document.getElementById('imp-hide-full');
    const excludeEarlyInput = document.getElementById('imp-exclude-early8');
    const reduceConflictInput = document.getElementById('imp-reduce-conflict');
    const detailsInput = document.getElementById('imp-fetch-bd');
    const delayInput = document.getElementById('imp-delay');
    const searchButton = document.getElementById('btn-do-live-search');
    const continueButton = document.getElementById('btn-continue-live-search');
    const results = document.getElementById('imp-live-results');
    const status = document.getElementById('imp-search-status');
    const detailsStatus = document.getElementById('imp-search-details-status');
    let lastQuery = null;
    let nextOffset = null;
    let baseStatusText = '';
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

    function refreshLiveResultsDisplay(preserveSelection = true) {
      if (!appState.liveCandidates.length) return;
      const stats = renderLiveSearchCandidates({ preserveSelection });
      let text = baseStatusText || `找到 ${stats.totalCount} 个教学班。`;
      if (stats.hiddenFullCount > 0) {
        text += ` 已隐藏 ${stats.hiddenFullCount} 个已满班。`;
      } else if (appState.mode === 'round2' && hideFullInput && !hideFullInput.checked && lastQuery?.filter?.hide_full) {
        text += ' 已取消隐藏已满，重新搜索可查看已满教学班（仅作参考，不可导入）。';
      }
      if (stats.hiddenEarlyCount > 0) {
        text += ` 已排除 ${stats.hiddenEarlyCount} 个早八班，展示 ${stats.visibleCount} 个。`;
      } else if (!excludeEarlyInput.checked && lastQuery?.filter?.exclude_early_morning) {
        text += ' 已取消排除早八，重新点击「搜索课程」可拉取含早八教学班。';
      }
      if (reduceConflictInput.checked && stats.visibleCount > 0) {
        text += ` 无冲突 ${stats.noConflictCount} 个，有冲突 ${stats.conflictCount} 个。`;
      }
      status.textContent = text;
    }

    if (hideFullInput) hideFullInput.addEventListener('change', () => refreshLiveResultsDisplay(true));
    excludeEarlyInput.addEventListener('change', () => refreshLiveResultsDisplay(true));
    reduceConflictInput.addEventListener('change', () => refreshLiveResultsDisplay(true));

    function queueBreakdowns(query, candidates, startIndex) {
      if (appState.mode === 'round2' || !query.fetchDetails || !candidates.length) return;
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
          candidates.forEach((candidate, offset) => {
            const index = startIndex + offset;
            const enriched = detailsById.get(candidate.jxb_id);
            if (!enriched?.breakdown || appState.liveCandidates[index]?.jxb_id !== candidate.jxb_id) return;
            appState.liveCandidates[index] = enriched;
            const row = results.querySelector(`tr[data-idx="${index}"]`);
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
        baseStatusText = append
          ? `本批新增 ${added.length} 个教学班，累计 ${count} 个。`
          : `找到 ${count} 个教学班。`;
        if (res.partial) baseStatusText += ` ${res.warning || '部分课程查询失败，可重新搜索。'}`;
        if (nextOffset !== null) baseStatusText += ' 还有课程可继续搜索。';
        status.textContent = baseStatusText;
        if (!append || added.length) {
          if (appState.liveCandidates.length) {
            refreshLiveResultsDisplay(append);
          } else {
            renderLiveSearchCandidates({ preserveSelection: false });
          }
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
      const exclude_early_morning = data.has('exclude_early_morning');
      const hide_full = appState.mode === 'round2' && data.has('hide_full');
      const filter = day || start_period || end_period || period_count || exclude_early_morning || hide_full
        ? {
            day,
            start_period,
            end_period,
            period_count,
            ...(exclude_early_morning ? { exclude_early_morning: true } : {}),
            ...(hide_full ? { hide_full: true } : {}),
          }
        : null;
      if (start_period !== null && end_period !== null && start_period > end_period) {
        endInput.setCustomValidity('结束节次应等于或晚于起始节次。');
        endInput.setAttribute('aria-invalid', 'true');
        endInput.reportValidity();
        return;
      }
      runSearch({
        keyword,
        fetchDetails: appState.mode !== 'round2' && data.has('fetch_breakdowns'),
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
  async function openApplyPreview(rankOrPlanId) {
    const plan = typeof rankOrPlanId === 'string' && rankOrPlanId.includes(':')
      ? resolveDiffPlan(rankOrPlanId)
      : resolveDiffPlan(makePlanId(activeStrategyKey(), Number(rankOrPlanId)));
    if (!plan || plan.isEnrolledPlan || appState.applying) return;
    const preview = { rank: plan.rank, planId: plan.diffId, ids: plan.jxb_ids, token: null };
    appState.applyPreview = preview;
    const dialog = document.getElementById('modal-apply');
    const body = document.getElementById('apply-body');
    const confirm = document.getElementById('btn-confirm-apply');
    const isCurrent = () => dialog.open && appState.applyPreview === preview;

    const titleLbl = formatPlanLabel(plan, [plan], { full: true });
    document.getElementById('apply-title').textContent = `确认选课${titleLbl}`;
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
          body.querySelector('.apply-retry button').addEventListener('click', () => openApplyPreview(preview.planId || preview.rank));
        }
        return;
      }
      if (res.state) {
        applyAppState(res.state);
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
  // Round 2 Import Selected & Timed High-Availability Grab Console
  // -------------------------
  function toLocalDatetimeInputValue(date) {
    const pad2 = (n) => String(n).padStart(2, '0');
    return `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}T${pad2(date.getHours())}:${pad2(date.getMinutes())}:${pad2(date.getSeconds())}`;
  }

  function parsePortalTimeText(raw) {
    const text = String(raw || '').trim();
    const m = text.match(/(\d{4})[-/](\d{1,2})[-/](\d{1,2})[ T](\d{1,2}):(\d{2})(?::(\d{2}))?/);
    if (!m) return null;
    const d = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]), Number(m[4]), Number(m[5]), Number(m[6] || 0));
    return Number.isNaN(d.getTime()) ? null : d;
  }

  async function importAllSelectedCourses() {
    const r2Btn = document.getElementById('btn-r2-import-selected');
    const topBtn = document.getElementById('btn-import-selected');
    const topLbl = document.getElementById('btn-import-selected-label');
    const emptyBtn = document.getElementById('btn-empty-import-selected');
    const syncBtns = [r2Btn, topBtn, emptyBtn].filter(Boolean);
    syncBtns.forEach((b) => { b.disabled = true; });
    if (r2Btn) r2Btn.textContent = '导入中…';
    if (topLbl) topLbl.textContent = '导入中…';
    if (emptyBtn) emptyBtn.textContent = '导入中…';
    try {
      const res = await api().import_selected_courses('normal');
      if (!res.ok) {
        toast(res.error || '导入教务已选课程失败', 'err');
        return;
      }
      applyAppState(res.state);
      const warnSuffix = res.warning ? `（${res.warning}）` : '';
      toast(`已同步导入全部 ${res.imported} 门教务已选课程${warnSuffix}`, res.warning ? 'warn' : 'ok');
    } catch (err) {
      toast(`导入已选课程失败：${err.message}`, 'err');
    } finally {
      syncBtns.forEach((b) => { b.disabled = false; });
      if (r2Btn) r2Btn.textContent = '一键导入已选';
      if (topLbl) topLbl.textContent = '导入已选';
      if (emptyBtn) emptyBtn.textContent = '一键导入已选课表';
    }
  }

  function setGrabModalView(monitorMode) {
    appState.grabMonitorMode = monitorMode;
    document.getElementById('grab-config-panel')?.classList.toggle('hidden', monitorMode);
    document.getElementById('grab-monitor-panel')?.classList.toggle('hidden', !monitorMode);

    const active = isGrabActiveStatus(appState.grabStatus);
    document.getElementById('btn-grab-start')?.classList.toggle('hidden', monitorMode);
    document.getElementById('btn-grab-now')?.classList.toggle('hidden', monitorMode);
    document.getElementById('btn-grab-cancel')?.classList.toggle('hidden', !monitorMode || !active);
    document.getElementById('btn-grab-back-config')?.classList.toggle('hidden', !monitorMode || active);
    const closeBtn = document.getElementById('btn-grab-close');
    if (closeBtn) closeBtn.textContent = (monitorMode && active) ? '后台运行' : '关闭';
  }

  async function loadGrabPreview() {
    const sel = document.getElementById('grab-arr-select');
    const previewBox = document.getElementById('grab-preview-box');
    const startBtn = document.getElementById('btn-grab-start');
    const nowBtn = document.getElementById('btn-grab-now');
    if (!sel || !previewBox) return;

    const rank = Number(sel.value);
    const arr = appState.arrangements.find((a) => a.rank === rank);
    if (!arr) {
      previewBox.innerHTML = `<div class="empty-state">暂无可选方案，请先导入已选课程和未满候选课。</div>`;
      if (startBtn) startBtn.disabled = true;
      if (nowBtn) nowBtn.disabled = true;
      return;
    }
    appState.grabSelectedRank = rank;
    const dropUnmatched = Boolean(document.getElementById('grab-drop-unmatched')?.checked);
    previewBox.innerHTML = `<div class="empty-state" role="status">正在读取教务已选课程并计算退选 / 选入计划…</div>`;
    if (startBtn) startBtn.disabled = true;
    if (nowBtn) nowBtn.disabled = true;

    try {
      const res = await api().preview_round2_grab(arr.jxb_ids, dropUnmatched);
      if (!res.ok) {
        previewBox.innerHTML = `<div class="alert-box alert-danger" role="alert">无法生成抢课计划：${esc(res.error || '请确认已登录教务选课页')}</div>`;
        return;
      }
      const plan = res.plan;
      let html = '';
      if (plan.has_preset_drop) {
        html += `<div class="alert-box alert-danger">注意：此方案将退选<strong>系统预置或调整的课程</strong>，请确认无误后再启动定时抢课。</div>`;
      } else {
        html += `<div class="alert-box alert-info">到点后将并发退选不需要的课程，并立即抢入目标方案（无冲突新课直接并发开抢，冲突新课在对应退课成功的瞬间零延迟接力）。</div>`;
      }

      html += `<div class="diff-section"><h2>保留 · ${plan.keep.length} 门</h2>`;
      html += plan.keep.length
        ? plan.keep.map((k) => `<div class="diff-item keep">${esc(k.jxbmc)} (${esc(k.kch_id)}) · ${esc(k.teacher)}</div>`).join('')
        : `<div class="muted">无</div>`;
      html += `</div>`;

      html += `<div class="diff-section"><h2>将退选 · ${plan.to_drop.length} 门</h2>`;
      html += plan.to_drop.length
        ? plan.to_drop.map((d) => `
            <div class="diff-item drop">
              <b>${esc(d.jxbmc)}</b> (${esc(d.kch_id)}) ${d.is_preset ? '<span class="mini-pill mini-conflict">已预置</span>' : ''}
              <div class="muted">原因：${esc((d.reasons || []).join('；'))}</div>
            </div>`).join('')
        : `<div class="muted">无需退选任何课程</div>`;
      html += `</div>`;

      html += `<div class="diff-section"><h2>将抢入 · ${plan.to_enroll.length} 门</h2>`;
      html += plan.to_enroll.length
        ? plan.to_enroll.map((e) => {
            const depTag = (e.blocked_by || []).length
              ? '<span class="mini-pill mini-p-mid">退课后即时接力</span>'
              : '<span class="mini-pill mini-p-high">独立并发抢入</span>';
            return `
              <div class="diff-item enroll">
                <span class="desire-pill ${esc(e.desire)}">${esc(desireLabel(e.desire))}</span>
                <b>${esc(e.jxbmc)}</b> (${esc(e.kch_id)}) · ${esc(e.teacher)}
                ${depTag}
                ${seatBadgeMarkup(e)}
              </div>`;
          }).join('')
        : `<div class="muted">目标方案中的课程均已选上，无需新选。</div>`;
      html += `</div>`;

      previewBox.innerHTML = html;
      const nothingToDo = plan.to_drop.length === 0 && plan.to_enroll.length === 0;
      if (startBtn) startBtn.disabled = nothingToDo;
      if (nowBtn) nowBtn.disabled = nothingToDo;
    } catch (err) {
      previewBox.innerHTML = `<div class="alert-box alert-danger" role="alert">预检失败：${esc(err.message)}</div>`;
    }
  }

  function populateGrabConfig(preselectRank = null) {
    const sel = document.getElementById('grab-arr-select');
    const timeInput = document.getElementById('grab-target-time');
    if (!sel) return;
    if (!appState.arrangements.length) {
      sel.innerHTML = '<option value="">暂无可用选课方案</option>';
    } else {
      sel.innerHTML = appState.arrangements
        .map((a) => `<option value="${a.rank}">方案 #${a.rank} · 共 ${a.total_count} 门 · ${a.total_credits} 学分（特想 ${a.must_count}）</option>`)
        .join('');
      const targetRank = preselectRank ?? appState.grabSelectedRank ?? appState.previewRank ?? appState.arrangements[0].rank;
      if (appState.arrangements.some((a) => a.rank === targetRank)) {
        sel.value = String(targetRank);
      }
    }
    if (timeInput && !timeInput.value) {
      const portalStart = parsePortalTimeText(appState.portalStatus?.xkkssj);
      if (portalStart && portalStart.getTime() > Date.now() + 5000) {
        timeInput.value = toLocalDatetimeInputValue(portalStart);
      } else {
        const next = new Date(Date.now() + 60 * 1000);
        next.setSeconds(0, 0);
        timeInput.value = toLocalDatetimeInputValue(next);
      }
    }
  }

  function openGrabModal(preselectRank = null) {
    populateGrabConfig(preselectRank);
    if (isGrabActiveStatus(appState.grabStatus)) {
      setGrabModalView(true);
      renderGrabMonitor(appState.grabStatus);
      startGrabPolling();
    } else {
      setGrabModalView(false);
      loadGrabPreview();
    }
    openModal('modal-grab');
  }

  async function syncGrabClock() {
    const info = document.getElementById('grab-clock-info');
    const btn = document.getElementById('btn-grab-sync-clock');
    if (btn) btn.disabled = true;
    if (info) info.textContent = '正在校准教务服务器时间…';
    try {
      const res = await api().sync_portal_clock();
      if (!res.ok) {
        if (info) info.textContent = `校准失败：${res.error || '教务未就绪'}`;
        return;
      }
      const off = res.offset_ms;
      const offStr = off == null ? '未返回时间头' : `${off >= 0 ? '+' : ''}${off}ms`;
      if (info) info.textContent = `RTT ${res.rtt_ms}ms · 服务器偏移 ${offStr}`;
    } catch (err) {
      if (info) info.textContent = `校准失败：${err.message}`;
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function startGrab(immediate = false) {
    const sel = document.getElementById('grab-arr-select');
    const rank = Number(sel?.value);
    const arr = appState.arrangements.find((a) => a.rank === rank);
    if (!arr) {
      toast('请先选择一个目标选课方案', 'warn');
      return;
    }
    const targetTimeIso = immediate ? '' : (document.getElementById('grab-target-time')?.value || '').trim();
    if (!immediate && !targetTimeIso) {
      toast('请先选择预订开抢时间', 'warn');
      return;
    }
    const advanceMs = Number(document.getElementById('grab-advance-ms')?.value || 0) || 0;
    const durationSec = Number(document.getElementById('grab-duration-sec')?.value || 180) || 180;
    const concurrency = Number(document.getElementById('grab-concurrency')?.value || 2) || 2;
    const dropUnmatched = Boolean(document.getElementById('grab-drop-unmatched')?.checked);
    const rollbackOnFailure = Boolean(document.getElementById('grab-rollback')?.checked);

    try {
      const res = await api().start_round2_grab(
        arr.jxb_ids,
        targetTimeIso,
        arr.rank,
        advanceMs,
        durationSec,
        dropUnmatched,
        rollbackOnFailure,
        concurrency
      );
      if (!res.ok) {
        toast(res.error || '启动抢课失败', 'err');
        return;
      }
      appState.grabStatus = res.status;
      grabPollSnapshotMs = Number(res.status?.remaining_ms || 0);
      grabPollAtMono = Date.now();
      setGrabModalView(true);
      renderGrabMonitor(res.status);
      renderRound2WorkflowBar();
      startGrabPolling();
      toast(immediate ? '已立即启动高速抢课！' : '定时抢课已就绪，请保持应用开启', 'ok');
    } catch (err) {
      toast(`启动抢课失败：${err.message}`, 'err');
    }
  }

  function stopGrabPolling() {
    if (grabPollTimer) {
      clearInterval(grabPollTimer);
      grabPollTimer = null;
    }
    if (grabCountdownTimer) {
      clearInterval(grabCountdownTimer);
      grabCountdownTimer = null;
    }
  }

  function startGrabPolling() {
    if (!grabPollTimer) {
      grabPollTimer = setInterval(async () => {
        try {
          const res = await api().get_round2_grab_status();
          if (!res?.ok || !res.status) return;
          const prevActive = isGrabActiveStatus(appState.grabStatus);
          appState.grabStatus = res.status;
          grabPollSnapshotMs = Number(res.status.remaining_ms || 0);
          grabPollAtMono = Date.now();
          renderRound2WorkflowBar();
          if (document.getElementById('modal-grab')?.open && appState.grabMonitorMode) {
            renderGrabMonitor(res.status);
          }
          if (!isGrabActiveStatus(res.status)) {
            stopGrabPolling();
            if (prevActive) {
              const latestState = await api().get_app_state();
              applyAppState(latestState);
              if (document.getElementById('modal-grab')?.open) {
                setGrabModalView(true);
                renderGrabMonitor(res.status);
              }
              const ok = res.status.summary?.ok;
              toast(
                res.status.status === 'cancelled'
                  ? '抢课任务已停止'
                  : ok ? '二轮抢课目标方案全部完成！' : '二轮抢课已结束，请查看详细结果',
                ok ? 'ok' : 'warn'
              );
            }
          }
        } catch (_err) {
          // Ignore transient poll errors
        }
      }, 300);
    }
    if (!grabCountdownTimer) {
      grabCountdownTimer = setInterval(() => {
        if (!isGrabActiveStatus(appState.grabStatus)) return;
        const el = document.getElementById('grab-live-countdown');
        if (el && appState.grabStatus.status === 'armed') {
          const rem = Math.max(0, grabPollSnapshotMs - (Date.now() - grabPollAtMono));
          el.textContent = formatCountdownMs(rem);
        }
        renderRound2WorkflowBar();
      }, 100);
    }
  }

  function renderGrabMonitor(st) {
    if (!st) return;
    const banner = document.getElementById('grab-live-banner');
    const metrics = document.getElementById('grab-live-metrics');
    const itemsBox = document.getElementById('grab-live-items');
    const logsBox = document.getElementById('grab-live-logs');
    const footerHint = document.getElementById('grab-footer-hint');
    if (!banner || !metrics || !itemsBox || !logsBox) return;

    const drops = st.drops || [];
    const enrolls = st.enrolls || [];
    const rollbacks = st.rollbacks || [];
    const dropDone = drops.filter((d) => d.status === 'done').length;
    const enrollDone = enrolls.filter((e) => e.status === 'done').length;

    let bannerCls = 'state-armed';
    let headline = '定时抢课待命中';
    let subline = `目标方案 #${st.arrangement_rank || '-'} · 预定时间 ${st.target_time || '立即'}`;
    let rightHtml = '';

    if (st.waiting_for_backup && st.status !== 'cancelling') {
      bannerCls = 'state-outage';
      headline = '主站不可用 · 正在等待备链';
      subline = '已暂停提交。如需登录，请进入教务并打开「本研一体化选课」。';
      if (footerHint) footerHint.textContent = '备链就绪后将核对账号、轮次、已选课表和教学班标识';
    } else if (st.status === 'armed') {
      bannerCls = st.keepalive_warning ? 'state-outage' : 'state-armed';
      if (st.keepalive_warning) {
        headline = st.auth_warning ? '请重新登录教务' : '暂时无法确认教务会话';
        subline = st.keepalive_warning;
      }
      const rem = Math.max(0, grabPollSnapshotMs - (Date.now() - grabPollAtMono));
      rightHtml = `<div id="grab-live-countdown" class="grab-countdown">${formatCountdownMs(rem)}</div>`;
      if (footerHint) footerHint.textContent = '等待期间自动保持会话活跃，到点前 12 秒自动预热刷新教学班标识';
    } else if (st.status === 'prewarming') {
      bannerCls = 'state-running';
      headline = '开抢前预热中…';
      subline = '正在同步最新已选课表并预刷新教学班标识，即将零延迟触发';
      rightHtml = '<span class="mini-pill mini-p-mid">预热就绪</span>';
    } else if (st.status === 'running') {
      const outage = st.health_state === 'outage_404' || st.health_state === 'congested' || st.health_state === 'rate_limited' || st.health_state === 'auth_warning' || st.health_state === 'risk_stopped';
      bannerCls = outage ? 'state-outage' : 'state-running';
      const healthLabel = {
        healthy: '服务正常 · 错峰并发执行中',
        not_open: st.in_probe_mode
          ? `尚未开放 · 单探针低频探测中（间隔 ${st.current_backoff_ms}ms）`
          : '尚未开放 · 等待教务放行',
        outage_404: st.in_probe_mode
          ? `网站 404 · 单探针抗压探测中（间隔 ${st.current_backoff_ms}ms）`
          : '检测到网站 404 · 自动重试中',
        congested: st.in_probe_mode
          ? `极高并发拥堵 · 单探针保护中（间隔 ${st.current_backoff_ms}ms）`
          : '教务高并发拥堵 · 自动重试中',
        rate_limited: `触发限流/403 · 并发降至 1 退避中（间隔 ${st.current_backoff_ms}ms）`,
        risk_stopped: '风控熔断 · 已自动停止以保护账号',
        auth_warning: '警告：登录态疑似失效，请检查教务页！',
      }[st.health_state] || '抢课执行中';
      headline = healthLabel;
      subline = `目标方案 #${st.arrangement_rank || '-'} · 恢复后将自动补齐剩余课程（当前并发 ${st.current_concurrency || 1}）`;
      rightHtml = `<span class="mini-pill ${outage ? 'mini-conflict' : 'mini-p-high'}">第 ${st.wave_count || 1} 轮</span>`;
      if (footerHint) footerHint.textContent = `重试上限 ${st.max_duration_sec} 秒（遇风控/验证码将自动熔断保护）`;
    } else if (st.status === 'cancelling') {
      bannerCls = 'state-outage';
      headline = '正在安全停止抢课任务…';
      subline = '等待当前在途请求结束，旧任务退出前不会发起新提交';
      rightHtml = '<span class="mini-pill mini-p-mid">停止中</span>';
    } else if (st.status === 'verifying') {
      bannerCls = 'state-running';
      headline = '正在核验教务最终已选课表…';
      subline = '独立最终核验阶段（限时 ≤ 6 秒），以教务实际已选课表为准';
      rightHtml = '<span class="mini-pill mini-p-mid">核验中</span>';
    } else if (st.status === 'completed') {
      const ok = Boolean(st.summary?.ok);
      const verified = st.summary?.verified !== false;
      const riskStopped = Boolean(st.summary?.risk_stopped);
      const grabSec = ((st.summary?.grab_elapsed_ms ?? st.summary?.total_elapsed_ms ?? 0) / 1000).toFixed(2);
      const verifySec = ((st.summary?.verify_elapsed_ms ?? 0) / 1000).toFixed(2);
      bannerCls = ok ? 'state-done' : 'state-outage';
      if (riskStopped) {
        headline = '抢课已触发风控熔断并自动停止';
        subline = `${st.summary?.risk_stop_reason || '检测到限流/校验/风控拦截'} · 执行 ${grabSec}s · 请打开教务页确认状态`;
        rightHtml = '<span class="mini-pill mini-conflict">风控熔断</span>';
        if (footerHint) footerHint.textContent = '为保护账号安全已提前熔断并跳过自动回滚，请返回教务页核对';
      } else if (!verified) {
        headline = '抢课已结束，但最终课表核验失败（存在待核验项）';
        subline = `执行阶段 ${grabSec}s · 核验阶段 ${verifySec}s（查询失败）· 请打开教务页核对实际选课结果`;
        rightHtml = '<span class="mini-pill mini-p-mid">待核验</span>';
        if (footerHint) footerHint.textContent = '因最终核验未成功，未覆盖本地已选状态，请手动刷新教务核对';
      } else {
        headline = ok ? '抢课完成 · 已核验目标方案全部生效！' : '抢课结束 · 已核验部分课程未成功（请查看下方明细）';
        subline = `执行阶段 ${grabSec}s · 最终核验 ${verifySec}s · 共执行 ${st.wave_count || 0} 轮`;
        rightHtml = `<span class="mini-pill ${ok ? 'mini-p-high' : 'mini-conflict'}">${ok ? '已核验全成功' : '部分完成'}</span>`;
        if (footerHint) footerHint.textContent = '已按教务最终已选课表同步回本地课表';
      }
    } else if (st.status === 'cancelled') {
      bannerCls = 'state-outage';
      headline = '抢课任务已手动停止';
      rightHtml = '<span class="mini-pill mini-p-na">已停止</span>';
    } else if (st.status === 'failed') {
      bannerCls = 'state-outage';
      headline = `抢课任务异常中止：${st.error || '未知错误'}`;
      rightHtml = '<span class="mini-pill mini-conflict">异常</span>';
    }

    banner.className = `grab-live-banner ${bannerCls}`;
    banner.innerHTML = `
      <div>
        <div style="font-weight:750;font-size:0.9375rem">${esc(headline)}</div>
        <div class="muted" style="color:inherit;opacity:0.85">${esc(subline)}</div>
      </div>
      ${rightHtml}
    `;

    metrics.innerHTML = `
      <div class="grab-metric-box"><span>执行轮次</span><strong>${st.wave_count || 0}</strong></div>
      <div class="grab-metric-box"><span>总请求数</span><strong>${st.total_requests || 0}</strong></div>
      <div class="grab-metric-box"><span>404 / 拥堵</span><strong>${st.http_404_count || 0} / ${st.congestion_count || 0}</strong></div>
      <div class="grab-metric-box"><span>退课进度</span><strong>${dropDone} / ${drops.length}</strong></div>
      <div class="grab-metric-box"><span>选课进度</span><strong>${enrollDone} / ${enrolls.length}</strong></div>
    `;

    const statusPill = (status, attempts) => {
      if (status === 'done') return '<span class="mini-pill mini-p-high">✅ 成功</span>';
      if (status === 'unverified') return '<span class="mini-pill mini-p-mid">⚠ 待核验</span>';
      if (status === 'failed_full') return '<span class="mini-pill mini-conflict">❌ 已满</span>';
      if (status === 'failed_permanent') return '<span class="mini-pill mini-conflict">❌ 失败</span>';
      return `<span class="mini-pill mini-p-mid">${attempts > 0 ? `↻ 重试中 (${attempts})` : '等待中'}</span>`;
    };

    const rowCls = (status) => status === 'done'
      ? 'status-done'
      : (status === 'failed_full' || status === 'failed_permanent' || status === 'unverified') ? 'status-fail' : '';

    let itemsHtml = '';
    if (drops.length) {
      itemsHtml += `<div class="diff-section"><h2>退课任务（${dropDone}/${drops.length}）</h2>` + drops.map((d) => `
        <div class="grab-item-row ${rowCls(d.status)}">
          <div>
            <b>${esc(d.name)}</b> <span class="muted">${esc(d.kch_id)}</span>
            <div class="muted">${esc(d.last_msg || '')}${d.elapsed_ms ? ` · ${d.elapsed_ms}ms` : ''}</div>
          </div>
          ${statusPill(d.status, d.attempts)}
        </div>`).join('') + `</div>`;
    }
    if (enrolls.length) {
      itemsHtml += `<div class="diff-section"><h2>选课任务（${enrollDone}/${enrolls.length}）</h2>` + enrolls.map((e) => `
        <div class="grab-item-row ${rowCls(e.status)}">
          <div>
            <span class="desire-pill ${esc(e.desire)}">${esc(desireLabel(e.desire))}</span>
            <b>${esc(e.name)}</b> <span class="muted">${esc(e.kch_id)}</span>
            <div class="muted">${esc(e.last_msg || '')}${e.elapsed_ms ? ` · ${e.elapsed_ms}ms` : ''}</div>
          </div>
          ${statusPill(e.status, e.attempts)}
        </div>`).join('') + `</div>`;
    }
    if (rollbacks.length) {
      itemsHtml += `<div class="diff-section"><h2>安全回滚（${rollbacks.filter((r) => r.ok).length}/${rollbacks.length}）</h2>` + rollbacks.map((r) => `
        <div class="grab-item-row ${r.ok ? 'status-done' : 'status-fail'}">
          <div><b>${esc(r.name)}</b> <span class="muted">${esc(r.msg)}</span></div>
          <span class="mini-pill ${r.ok ? 'mini-p-high' : 'mini-conflict'}">${r.ok ? '✅ 已回滚' : '❌ 回滚失败'}</span>
        </div>`).join('') + `</div>`;
    }
    itemsBox.innerHTML = itemsHtml || '<div class="muted">无需要变更的退选或选入条目。</div>';

    const events = st.events || [];
    logsBox.innerHTML = events.length
      ? events.map((ev) => `
          <div class="grab-log-line level-${esc(ev.level || 'info')}">
            <span class="log-ts">[${esc(ev.ts)}]</span>
            <span><b>${esc(ev.name)}</b> ${esc(ev.msg)}${ev.elapsed_ms ? ` (${ev.elapsed_ms}ms)` : ''}</span>
          </div>`).join('')
      : '<div class="muted">暂无日志。</div>';
    logsBox.scrollTop = logsBox.scrollHeight;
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

  let updateBusy = false;
  async function checkUpdates(action) {
    if (updateBusy) return;
    updateBusy = true;
    const status = document.getElementById('update-status');
    const link = document.getElementById('btn-updates');
    const install = document.getElementById('btn-install-update');
    const check = document.getElementById('btn-recheck');
    const auto = document.getElementById('update-auto');
    install.disabled = check.disabled = auto.disabled = true;
    status.textContent = action === 'install' ? '正在下载并校验安装包…' : '正在检查更新…';
    try {
      const result = await api().check_updates(action);
      if (result.failed) toast(result.message, 'warn');
      link.textContent = result.staged ? '待安装' : result.newer ? '有更新' : 'v' + result.current;
      link.classList.toggle('available', Boolean(result.staged || result.newer));
      status.textContent = '当前版本 v' + result.current + ' · ' + (result.message || '点击检查更新获取最新版本');
      auto.checked = result.auto;
      document.getElementById('update-choice').classList.toggle('hidden', !result.packaged);
      document.getElementById('update-note').textContent = result.packaged
        ? '安装前会校验 SHA-256。正常退出后安装，Linux 需要系统授权。'
        : '源码运行仅提供版本检查，不会改动本地代码。';
      install.classList.toggle('hidden', !result.installable);
    } catch (err) {
      status.textContent = '检查更新失败，请稍后重试';
    } finally {
      install.disabled = check.disabled = auto.disabled = false;
      updateBusy = false;
    }
  }

  function bindEvents() {
    document.getElementById('btn-updates').addEventListener('click', () => {
      openModal('modal-updates');
      checkUpdates('check');
    });
    document.getElementById('btn-recheck').addEventListener('click', () => checkUpdates('check'));
    document.getElementById('btn-install-update').addEventListener('click', () => checkUpdates('install'));
    document.getElementById('btn-release-page').addEventListener('click', () => api().open_releases());
    document.getElementById('update-auto').addEventListener('change', async (event) => {
      const toggle = event.target;
      toggle.checked = await api().set_auto_update(toggle.checked);
      if (toggle.checked) checkUpdates('startup');
    });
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
        toast(
          btn.dataset.mode === 'round2'
            ? '已切换至二轮选课模式：先导入已选课，筛选未满课并定时抢课'
            : '已切换至一轮选课模式',
          'ok'
        );
      });
    });

    // Round 2 workflow bar & Round 1 import-selected actions
    document.getElementById('btn-r2-import-selected')?.addEventListener('click', importAllSelectedCourses);
    document.getElementById('btn-import-selected')?.addEventListener('click', importAllSelectedCourses);
    document.getElementById('btn-empty-import-selected')?.addEventListener('click', importAllSelectedCourses);
    document.getElementById('btn-r2-open-import')?.addEventListener('click', () => {
      document.getElementById('btn-open-import').click();
    });
    document.getElementById('btn-r2-open-grab')?.addEventListener('click', () => {
      openGrabModal();
    });

    // Grab modal controls
    document.getElementById('grab-arr-select')?.addEventListener('change', loadGrabPreview);
    document.getElementById('grab-drop-unmatched')?.addEventListener('change', loadGrabPreview);
    document.getElementById('btn-grab-refresh-preview')?.addEventListener('click', loadGrabPreview);
    document.getElementById('btn-grab-sync-clock')?.addEventListener('click', syncGrabClock);
    document.querySelectorAll('[data-grab-quick]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const timeInput = document.getElementById('grab-target-time');
        if (!timeInput) return;
        const kind = btn.dataset.grabQuick;
        if (kind === 'portal-start') {
          const parsed = parsePortalTimeText(appState.portalStatus?.xkkssj);
          if (parsed) timeInput.value = toLocalDatetimeInputValue(parsed);
        } else if (kind === 'next-hour') {
          const d = new Date();
          d.setMinutes(0, 0, 0);
          d.setHours(d.getHours() + 1);
          timeInput.value = toLocalDatetimeInputValue(d);
        } else if (kind === 'plus-30s') {
          timeInput.value = toLocalDatetimeInputValue(new Date(Date.now() + 30 * 1000));
        }
      });
    });
    document.getElementById('btn-grab-start')?.addEventListener('click', () => startGrab(false));
    document.getElementById('btn-grab-now')?.addEventListener('click', () => startGrab(true));
    document.getElementById('btn-grab-cancel')?.addEventListener('click', async () => {
      const res = await api().cancel_round2_grab();
      if (res?.status) {
        appState.grabStatus = res.status;
        renderGrabMonitor(res.status);
        renderRound2WorkflowBar();
      }
    });
    document.getElementById('btn-grab-back-config')?.addEventListener('click', () => {
      setGrabModalView(false);
      loadGrabPreview();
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
      const label = document.getElementById('btn-refresh-bd-label');
      const isRound2 = appState.mode === 'round2';
      btn.disabled = true;
      if (label) label.textContent = isRound2 ? '刷新余量中...' : '采集中...';
      try {
        const res = isRound2
          ? await api().refresh_round2_seats(240)
          : await api().refresh_pool_breakdowns(380);
        if (res.ok) {
          applyAppState(res.state);
          toast(
            `已刷新 ${res.updated} 个教学班${isRound2 ? '余量' : '明细'}`
            + (res.failed.length ? `（${res.failed.length} 失败）` : ''),
            res.failed.length ? 'warn' : 'ok'
          );
        } else {
          toast(res.error || '刷新失败', 'err');
        }
      } finally {
        btn.disabled = false;
        if (label) label.textContent = appState.mode === 'round2' ? '刷新余量' : '刷新明细';
      }
    });

    ['btn-open-import', 'btn-empty-import'].forEach((id) => {
      document.getElementById(id).addEventListener('click', () => {
        if (appState.liveCandidates.length) renderLiveSearchCandidates({ preserveSelection: true });
        if (appState.scanCandidates.length) renderImportCandidates('imp-scan-results', appState.scanCandidates, 'scan', { preserveSelection: true });
        openModal('modal-import');
        updateImportSelectedCount();
      });
    });

    document.querySelectorAll('.tt-view-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        appState.timetableView = btn.dataset.ttView === 'enrolled' ? 'enrolled' : 'all';
        appState.previewPlanId = null;
        appState.previewRank = null;
        appState.diffPreviewActive = false;
        renderTimetable();
        renderArrangements();
        renderEnrolledTab();
      });
    });

    document.getElementById('btn-diff-enrolled')?.addEventListener('click', () => {
      openEnrolledDiff();
    });

    document.getElementById('btn-open-diff-modal').addEventListener('click', () => {
      openArrDiffModal();
    });

    document.getElementById('btn-exit-preview').addEventListener('click', () => {
      appState.previewPlanId = null;
      appState.previewRank = null;
      appState.diffPreviewActive = false;
      renderTimetable();
      renderArrangements();
      renderEnrolledTab();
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
      appState.timetableView = 'all';
      appState.previewPlanId = null;
      appState.previewRank = null;
      appState.compareIds = [];
      appState.compareRanks = [];
      appState.diffBaseId = null;
      appState.diffBaseRank = null;
      appState.diffPreviewActive = false;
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
    document.getElementById('arr-compare-bar').addEventListener('click', (e) => {
      if (e.target.closest('[data-diff-enrolled]')) {
        openEnrolledDiff();
        return;
      }
      if (e.target.closest('[data-diff-cross-strategies]')) {
        openCrossStrategyDiff();
        return;
      }
      const quickBtn = e.target.closest('[data-quick-diff]');
      if (quickBtn) {
        openArrDiffModal(Number(quickBtn.dataset.quickDiff));
        return;
      }
      if (e.target.closest('[data-open-diff]')) {
        openArrDiffModal();
        return;
      }
      if (e.target.closest('[data-toggle-tt-diff]')) {
        appState.diffPreviewActive = !appState.diffPreviewActive;
        if (appState.diffPreviewActive) {
          appState.previewPlanId = null;
          appState.previewRank = null;
        }
        renderTimetable();
        renderArrangements();
        renderEnrolledTab();
        return;
      }
      if (e.target.closest('[data-clear-diff]')) {
        appState.compareIds = [];
        appState.compareRanks = [];
        appState.diffBaseId = null;
        appState.diffBaseRank = null;
        appState.diffPreviewActive = false;
        renderTimetable();
        renderArrangements();
        renderEnrolledTab();
      }
    });
    document.getElementById('arrangements-list').addEventListener('click', (e) => {
      const cmp = e.target.closest('.btn-arr-compare');
      if (cmp) {
        const planId = cmp.dataset.planId || makePlanId(activeStrategyKey(), Number(cmp.dataset.rank));
        const r = Number(cmp.dataset.rank);
        toggleComparePlan(planId);
        document.querySelector(`.btn-arr-compare[data-rank="${r}"]`)?.focus();
        return;
      }
      const pv = e.target.closest('.btn-arr-preview');
      if (pv) {
        const planId = pv.dataset.planId || makePlanId(activeStrategyKey(), Number(pv.dataset.rank));
        const r = Number(pv.dataset.rank);
        appState.diffPreviewActive = false;
        appState.previewPlanId = appState.previewPlanId === planId ? null : planId;
        syncLegacyRankFields();
        renderTimetable();
        renderArrangements();
        renderEnrolledTab();
        document.querySelector(`.btn-arr-preview[data-rank="${r}"]`)?.focus();
        return;
      }
      const ap = e.target.closest('.btn-arr-apply');
      if (ap) {
        openApplyPreview(ap.dataset.planId || Number(ap.dataset.rank));
        return;
      }
      const gr = e.target.closest('.btn-arr-grab');
      if (gr) {
        openGrabModal(Number(gr.dataset.rank));
      }
    });

    // Enrolled tab actions
    document.getElementById('enrolled-summary-bar')?.addEventListener('click', (e) => {
      if (e.target.closest('[data-enrolled-sync]')) {
        importAllSelectedCourses();
        return;
      }
      if (e.target.closest('[data-enrolled-toggle-tt]')) {
        const viewingEnrolled = !appState.diffPreviewActive && !getActivePreviewPlan() && appState.timetableView === 'enrolled';
        appState.timetableView = viewingEnrolled ? 'all' : 'enrolled';
        appState.previewPlanId = null;
        appState.previewRank = null;
        appState.diffPreviewActive = false;
        renderTimetable();
        renderArrangements();
        renderEnrolledTab();
        return;
      }
      if (e.target.closest('[data-enrolled-diff]')) {
        openEnrolledDiff();
      }
    });
    document.getElementById('enrolled-list')?.addEventListener('change', async (e) => {
      const sel = e.target.closest('.pool-desire-sel');
      if (sel) {
        const res = await api().update_desire(sel.dataset.jxb, sel.value, false);
        applyAppState(res.state);
        toast('已更新想要程度', 'ok');
      }
    });
    document.getElementById('enrolled-list')?.addEventListener('click', async (e) => {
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

    const diffDialog = document.getElementById('modal-arr-diff');
    diffDialog.addEventListener('click', (e) => {
      const presetBtn = e.target.closest('[data-diff-preset]');
      if (presetBtn) {
        const preset = presetBtn.dataset.diffPreset;
        if (preset === 'cross3') {
          openCrossStrategyDiff({ openDialog: true });
        } else if (preset === 'enrolled-vs-top') {
          openEnrolledDiff(appState.arrangements.length ? [makePlanId(activeStrategyKey(), appState.arrangements[0].rank)] : [], { openDialog: true });
        } else if (preset === 'enrolled-vs-cross3') {
          const targets = ROUND1_STRATEGIES
            .map((s) => {
              const list = getStrategyArrangements(s.key);
              return list.length ? makePlanId(s.key, list[0].rank) : null;
            })
            .filter(Boolean);
          openEnrolledDiff(targets, { openDialog: true });
        } else if (preset === 'top3') {
          const strat = activeStrategyKey();
          const ids = appState.arrangements.slice(0, 3).map((a) => makePlanId(strat, a.rank));
          appState.compareIds = ids;
          appState.diffBaseId = ids[0] ?? null;
          syncLegacyRankFields();
          renderArrDiffModal();
          renderArrangements();
          renderTimetable();
        }
        return;
      }
      const chip = e.target.closest('[data-diff-plan-id], [data-diff-chip]');
      if (chip) {
        const planId = chip.dataset.diffPlanId || makePlanId(activeStrategyKey(), Number(chip.dataset.diffChip));
        toggleComparePlan(planId);
        diffDialog.querySelector(`[data-diff-plan-id="${CSS?.escape ? CSS.escape(planId) : planId}"]`)?.focus();
        return;
      }
      if (e.target.closest('[data-diff-view-enrolled]')) {
        appState.diffPreviewActive = false;
        appState.previewPlanId = null;
        appState.previewRank = null;
        appState.timetableView = 'enrolled';
        closeModal('modal-arr-diff');
        renderTimetable();
        renderArrangements();
        renderEnrolledTab();
        return;
      }
      const singlePrev = e.target.closest('[data-diff-single-preview]');
      if (singlePrev) {
        const raw = singlePrev.dataset.diffSinglePreview;
        const planId = raw.includes(':') ? raw : makePlanId(activeStrategyKey(), Number(raw));
        appState.diffPreviewActive = false;
        appState.previewPlanId = planId;
        syncLegacyRankFields();
        closeModal('modal-arr-diff');
        renderTimetable();
        renderArrangements();
        renderEnrolledTab();
        return;
      }
      const applyBtn = e.target.closest('[data-diff-apply]');
      if (applyBtn) {
        const raw = applyBtn.dataset.diffApply;
        closeModal('modal-arr-diff');
        openApplyPreview(raw.includes(':') ? raw : Number(raw));
        return;
      }
      const grabBtn = e.target.closest('[data-diff-grab]');
      if (grabBtn) {
        const r = Number(grabBtn.dataset.diffGrab);
        closeModal('modal-arr-diff');
        openGrabModal(r);
      }
    });
    diffDialog.addEventListener('change', (e) => {
      if (e.target.id === 'arr-diff-base') {
        const val = String(e.target.value || '');
        appState.diffBaseId = (val === ENROLLED_PLAN_ID || val.includes(':'))
          ? val
          : makePlanId(activeStrategyKey(), Number(val));
        syncLegacyRankFields();
        renderArrDiffModal();
        if (appState.diffPreviewActive) renderTimetable();
        return;
      }
      if (e.target.id === 'arr-diff-only-changes') {
        appState.diffOnlyChanges = e.target.checked;
        renderArrDiffModal();
      }
    });
    document.getElementById('btn-diff-to-timetable').addEventListener('click', () => {
      if (getSelectedDiffPlans().length < 2) return;
      appState.previewPlanId = null;
      appState.previewRank = null;
      appState.diffPreviewActive = true;
      closeModal('modal-arr-diff');
      renderTimetable();
      renderArrangements();
      renderEnrolledTab();
      toast('已在主课表中开启多方案 Diff 对比预览', 'ok');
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
      const fetchBd = document.getElementById('scan-fetch-bd').checked;
      const statusEl = document.getElementById('scan-status');
      const btn = document.getElementById('btn-scan-selected');
      btn.disabled = true;
      statusEl.textContent = fetchBd
        ? '正在读取教务已选课程并补全课容量与人数明细...'
        : '正在读取教务当前已选课程并补全课容量...';
      try {
        const res = await api().fetch_live_selected(fetchBd, 350);
        if (!res.ok) {
          statusEl.textContent = '读取失败：' + res.error;
          toast(res.error, 'err');
          return;
        }
        const list = (res.selected || []).map((s) => ({
          ...s,
          source: s.source || 'page_scan',
          probability: s.probability || { p: null, p_percent: null },
        }));
        appState.scanCandidates = list;
        statusEl.textContent = `读取到 ${list.length} 门当前教务已选课程（勾选后导入）。`;
        renderImportCandidates('imp-scan-results', appState.scanCandidates, 'scan');
      } catch (err) {
        statusEl.textContent = `读取失败。${err.message}`;
      } finally {
        btn.disabled = false;
      }
    });

    // Check-all & batch desire for import tables
    ['imp', 'scan'].forEach((idPrefix) => {
      const clsPrefix = idPrefix === 'imp' ? 'live' : 'scan';
      document.getElementById(`${idPrefix}-check-all`).addEventListener('change', (e) => {
        document.querySelectorAll(`.${clsPrefix}-chk:not(:disabled)`).forEach((c) => (c.checked = e.target.checked));
        updateImportSelectedCount();
      });
      document.getElementById(`${idPrefix}-batch-desire`).addEventListener('change', (e) => {
        document.querySelectorAll(`.${clsPrefix}-desire:not(:disabled)`).forEach((s) => (s.value = e.target.value));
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
      const checked = document.querySelectorAll(`.${prefix}-chk:checked:not(:disabled)`);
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
      if (res.state) applyAppState(res.state);
      if (!res.ok) {
        toast(res.error || '导入失败', 'err');
        return;
      }
      closeModal('modal-import');
      const skippedHint = res.skipped_full ? `（已跳过 ${res.skipped_full} 个已满班）` : '';
      toast(`已成功导入 ${res.imported} 个教学班${skippedHint}`, res.skipped_full ? 'warn' : 'ok');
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
      const isRound2 = appState.mode === 'round2';
      const cap = parseInt(document.getElementById('man-cap').value || '0', 10) || 0;
      const preset = parseInt(document.getElementById('man-preset').value || '0', 10) || 0;
      const senior = parseInt(document.getElementById('man-senior').value || '0', 10) || 0;
      const plan = parseInt(document.getElementById('man-plan').value || '0', 10) || 0;
      const enrolled = isRound2
        ? (parseInt(document.getElementById('man-enrolled')?.value || '0', 10) || 0)
        : (preset + senior + plan);
      if (isRound2 && cap > 0 && enrolled >= cap) {
        toast('二轮选课仅允许导入未满的教学班（当前已选人数需小于总名额）', 'warn');
        return;
      }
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
        ref_enrolled: enrolled,
        desire: document.getElementById('man-desire').value,
        manual_preset: !isRound2 && tier === 'preset',
        manual_senior: !isRound2 && tier === 'senior',
        breakdown: isRound2 ? null : {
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
      if (res.state) applyAppState(res.state);
      if (!res.ok) {
        toast(res.error || '导入失败', 'err');
        return;
      }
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
    checkUpdates('startup');
  }

  if (window.__SHU_TEST_HOOKS__) {
    window.__SHU_TEST_HOOKS__ = {
      appState,
      applyAppState,
      hasEarlyMorning,
      countEarlyMorningSlots,
      analyzeCandidateConflicts,
      isCourseFull,
      courseRemainingSeats,
      renderImportCandidates,
      renderLiveSearchCandidates,
      buildEnrolledPlan,
      getSelectedDiffPlans,
      buildMultiArrangementDiff,
      buildTimetableDiffContext,
      toggleComparePlan,
      toggleCompareRank,
      openCrossStrategyDiff,
      openEnrolledDiff,
      openArrDiffModal,
      renderArrDiffModal,
      renderTimetable,
      renderEnrolledTab,
      renderGrabMonitor,
    };
  }

  if (window.pywebview && window.pywebview.api) {
    init();
  } else {
    window.addEventListener('pywebviewready', init);
  }
})();
