/* 统一曲线时间窗口控制器：支持「当分/当时/当日/当月/当年」胶囊、「左移/切中/右移」平移模式、周期步进及手动指定某分/时/日/月/年。 */
(() => {
  'use strict';

  const UNITS = [
    { id: 'minute', label: '当分', title: '按分钟查看（1 分钟）' },
    { id: 'hour', label: '当时', title: '按小时查看（1 小时）' },
    { id: 'day', label: '当日', title: '按自然日查看（24 小时）' },
    { id: 'month', label: '当月', title: '按自然月查看' },
    { id: 'year', label: '当年', title: '按自然年查看' },
  ];

  const PAN_MODES = [
    { id: 'right', label: '自然周期', title: '自然整周期（00:00:00 至 59:59 / 23:59:59 / 月末）' },
    { id: 'center', label: '切中', title: '切中模式：当前/指定时刻居中，左右对称' },
    { id: 'left', label: '左移', title: '滚动模式：最新时刻贴右' },
  ];

  const VALID_UNITS = new Set(UNITS.map((u) => u.id));
  const VALID_PANS = new Set(PAN_MODES.map((p) => p.id));

  function pad2(n) {
    return String(n).padStart(2, '0');
  }

  function normalizeUnit(unit, fallback = 'hour') {
    return VALID_UNITS.has(unit) ? unit : fallback;
  }

  function normalizePanMode(panMode, fallback = 'right') {
    return VALID_PANS.has(panMode) ? panMode : fallback;
  }

  /** 计算指定时刻所属自然整周期的闭区间 [start, end]（结束至 :59.999 / 23:59:59.999）及周期跨度 span。 */
  function naturalBounds(anchorMs, unit) {
    const d = new Date(anchorMs);
    const y = d.getFullYear();
    const m = d.getMonth();
    const day = d.getDate();
    const h = d.getHours();
    const min = d.getMinutes();
    let start;
    let nextStart;
    switch (unit) {
      case 'minute':
        start = new Date(y, m, day, h, min, 0, 0).getTime();
        nextStart = start + 60_000;
        break;
      case 'hour':
        start = new Date(y, m, day, h, 0, 0, 0).getTime();
        nextStart = start + 3_600_000;
        break;
      case 'day':
        start = new Date(y, m, day, 0, 0, 0, 0).getTime();
        nextStart = new Date(y, m, day + 1, 0, 0, 0, 0).getTime();
        break;
      case 'month':
        start = new Date(y, m, 1, 0, 0, 0, 0).getTime();
        nextStart = new Date(y, m + 1, 1, 0, 0, 0, 0).getTime();
        break;
      case 'year':
        start = new Date(y, 0, 1, 0, 0, 0, 0).getTime();
        nextStart = new Date(y + 1, 0, 1, 0, 0, 0, 0).getTime();
        break;
      default:
        start = new Date(y, m, day, h, 0, 0, 0).getTime();
        nextStart = start + 3_600_000;
        break;
    }
    return { start, end: nextStart - 1, nextStart, span: Math.max(60_000, nextStart - start) };
  }

  /** 按当前周期跨度前后平移 anchorMs（精确处理自然月/闰年）。 */
  function shiftAnchor(anchorMs, unit, delta) {
    const step = Number(delta) || 0;
    if (!step) return anchorMs;
    const d = new Date(anchorMs);
    switch (unit) {
      case 'minute':
        return anchorMs + step * 60_000;
      case 'hour':
        return anchorMs + step * 3_600_000;
      case 'day':
        d.setDate(d.getDate() + step);
        return d.getTime();
      case 'month':
        d.setMonth(d.getMonth() + step);
        return d.getTime();
      case 'year':
        d.setFullYear(d.getFullYear() + step);
        return d.getTime();
      default:
        return anchorMs + step * 3_600_000;
    }
  }

  /** 根据单位、平移模式、实时基准时刻与可选锁定锚点计算 [start, end] 与 span。 */
  function computeRange(state, nowMs = Date.now()) {
    const unit = normalizeUnit(state?.unit, 'hour');
    const panMode = normalizePanMode(state?.panMode, 'right');
    const pinned = Number.isFinite(state?.pinnedMs);
    const anchor = pinned ? state.pinnedMs : nowMs;
    const nat = naturalBounds(anchor, unit);
    const span = nat.span;

    if (panMode === 'right') {
      return { start: nat.start, end: nat.end, span, anchor, pinned, unit, panMode };
    }
    if (panMode === 'center') {
      const half = Math.round(span / 2);
      return { start: anchor - half, end: anchor + half - 1, span, anchor, pinned, unit, panMode };
    }
    // 'left'：最新时刻贴右端，历史向左滚动
    const end = pinned ? nat.end : anchor;
    return { start: end - span + 1, end, span, anchor, pinned, unit, panMode };
  }

  /** 将旧版分钟数近似映射为周期单位。 */
  function unitFromMinutes(minutes) {
    const m = Number(minutes);
    if (!Number.isFinite(m) || m <= 0) return 'hour';
    if (m <= 5) return 'minute';
    if (m <= 180) return 'hour';
    if (m <= 1440 * 3) return 'day';
    if (m <= 1440 * 45) return 'month';
    return 'year';
  }

  function formatDateInput(ms) {
    const d = new Date(ms);
    return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
  }

  function formatDateTimeMinuteInput(ms) {
    const d = new Date(ms);
    return `${formatDateInput(ms)}T${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
  }

  function formatMonthInput(ms) {
    const d = new Date(ms);
    return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}`;
  }

  /**
   * 创建一个标准化的时间窗口胶囊控件实例。
   * options:
   * - unit: 'minute' | 'hour' | 'day' | 'month' | 'year' (default 'hour')
   * - panMode: 'left' | 'center' | 'right' (default 'left')
   * - pinnedMs: number | null
   * - getNow: () => number (可选，默认 Date.now)
   * - onChange: (state, range) => void
   * - includeYear: boolean (默认 true，保留“当年”胶囊以便完整支持分/时/日/月/年)
   */
  function create(options = {}) {
    const getNow = typeof options.getNow === 'function' ? options.getNow : () => Date.now();
    const includeYear = options.includeYear !== false;
    const unitDefs = includeYear ? UNITS : UNITS.slice(0, 4);

    const state = {
      unit: normalizeUnit(options.unit, 'hour'),
      panMode: normalizePanMode(options.panMode, 'right'),
      pinnedMs: Number.isFinite(options.pinnedMs) ? Number(options.pinnedMs) : null,
    };

    const el = document.createElement('div');
    el.className = 'scada-tw-bar';
    el.setAttribute('role', 'group');
    el.setAttribute('aria-label', '时间窗口');

    // 1. 周期选择胶囊（当分 / 当时 / 当日 / 当月 / 当年）
    const unitSeg = document.createElement('div');
    unitSeg.className = 'scada-tw-seg';
    unitSeg.setAttribute('role', 'tablist');
    unitSeg.setAttribute('aria-label', '时间周期');
    const unitButtons = new Map();
    for (const u of unitDefs) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'scada-tw-btn';
      btn.dataset.twUnit = u.id;
      btn.textContent = u.label;
      btn.title = u.title;
      btn.setAttribute('role', 'tab');
      btn.addEventListener('click', () => {
        state.unit = u.id;
        // 点击「当分/当时/当日/当月/当年」一键回到当前自然整周期（00:00:00 ~ 59:59 / 23:59:59 / 月末）
        state.panMode = 'right';
        state.pinnedMs = null;
        syncUI();
        notify();
      });
      unitSeg.appendChild(btn);
      unitButtons.set(u.id, btn);
    }

    // 2. 极简三键平移胶囊（◀ | 当前 | ▶）
    const navSeg = document.createElement('div');
    navSeg.className = 'scada-tw-seg scada-tw-nav-seg';
    navSeg.setAttribute('role', 'group');
    navSeg.setAttribute('aria-label', '时间窗口平移');

    const prevBtn = document.createElement('button');
    prevBtn.type = 'button';
    prevBtn.className = 'scada-tw-btn scada-tw-arrow';
    prevBtn.textContent = '◀';
    prevBtn.title = '向前平移一个周期';
    prevBtn.setAttribute('aria-label', '向前平移一个周期');

    const currentBtn = document.createElement('button');
    currentBtn.type = 'button';
    currentBtn.className = 'scada-tw-btn';
    currentBtn.dataset.twPan = 'current';
    currentBtn.textContent = '当前';
    currentBtn.title = '回到当前自然整周期';

    const nextBtn = document.createElement('button');
    nextBtn.type = 'button';
    nextBtn.className = 'scada-tw-btn scada-tw-arrow';
    nextBtn.textContent = '▶';
    nextBtn.title = '向后平移一个周期';
    nextBtn.setAttribute('aria-label', '向后平移一个周期');

    prevBtn.addEventListener('click', () => {
      const base = Number.isFinite(state.pinnedMs) ? state.pinnedMs : getNow();
      state.panMode = 'right';
      state.pinnedMs = shiftAnchor(base, state.unit, -1);
      syncUI();
      notify();
    });

    currentBtn.addEventListener('click', () => {
      state.panMode = 'right';
      state.pinnedMs = null;
      syncUI();
      notify();
    });

    nextBtn.addEventListener('click', () => {
      const now = getNow();
      const base = Number.isFinite(state.pinnedMs) ? state.pinnedMs : now;
      const moved = shiftAnchor(base, state.unit, 1);
      const nowBounds = naturalBounds(now, state.unit);
      state.panMode = 'right';
      state.pinnedMs = moved >= nowBounds.start ? null : moved;
      syncUI();
      notify();
    });

    navSeg.append(prevBtn, currentBtn, nextBtn);

    // 3. 手动指定某分 / 某时 / 某日 / 某月 / 某年选择器（随周期动态切换）
    const pickerWrap = document.createElement('span');
    pickerWrap.className = 'scada-tw-picker-wrap';

    const minInput = document.createElement('input');
    minInput.type = 'datetime-local';
    minInput.title = '指定具体分钟';
    minInput.setAttribute('aria-label', '指定某分');

    const dateInput = document.createElement('input');
    dateInput.type = 'date';
    dateInput.title = '指定具体日期';
    dateInput.setAttribute('aria-label', '指定某日');

    const hourSelect = document.createElement('select');
    hourSelect.className = 'scada-tw-hour-sel';
    hourSelect.title = '指定具体小时';
    hourSelect.setAttribute('aria-label', '指定某时');
    for (let h = 0; h < 24; h++) {
      const opt = document.createElement('option');
      opt.value = String(h);
      opt.textContent = `${pad2(h)}时`;
      hourSelect.appendChild(opt);
    }

    const monthInput = document.createElement('input');
    monthInput.type = 'month';
    monthInput.title = '指定具体月份';
    monthInput.setAttribute('aria-label', '指定某月');

    const yearSelect = document.createElement('select');
    yearSelect.className = 'scada-tw-year-sel';
    yearSelect.title = '指定具体年份';
    yearSelect.setAttribute('aria-label', '指定某年');

    function populateYearSelect(selectedYear) {
      const curYear = new Date(getNow()).getFullYear();
      const minY = Math.min(curYear - 10, selectedYear - 2);
      const maxY = Math.max(curYear + 2, selectedYear + 1);
      yearSelect.replaceChildren();
      for (let y = maxY; y >= minY; y--) {
        const opt = document.createElement('option');
        opt.value = String(y);
        opt.textContent = `${y}年`;
        yearSelect.appendChild(opt);
      }
      yearSelect.value = String(selectedYear);
    }

    minInput.addEventListener('change', () => {
      if (!minInput.value) return;
      const ts = new Date(minInput.value).getTime();
      if (!Number.isFinite(ts)) return;
      state.unit = 'minute';
      state.panMode = 'right';
      state.pinnedMs = ts;
      syncUI();
      notify();
    });

    function applyDateHourChange() {
      if (!dateInput.value) return;
      const parts = dateInput.value.split('-').map(Number);
      if (parts.length !== 3 || parts.some((n) => !Number.isFinite(n))) return;
      const h = state.unit === 'hour' ? (Number(hourSelect.value) || 0) : 12;
      const ts = new Date(parts[0], parts[1] - 1, parts[2], h, 0, 0, 0).getTime();
      if (!Number.isFinite(ts)) return;
      state.panMode = 'right';
      state.pinnedMs = ts;
      syncUI();
      notify();
    }
    dateInput.addEventListener('change', applyDateHourChange);
    hourSelect.addEventListener('change', applyDateHourChange);

    monthInput.addEventListener('change', () => {
      if (!monthInput.value) return;
      const parts = monthInput.value.split('-').map(Number);
      if (parts.length !== 2 || parts.some((n) => !Number.isFinite(n))) return;
      const ts = new Date(parts[0], parts[1] - 1, 1, 0, 0, 0, 0).getTime();
      if (!Number.isFinite(ts)) return;
      state.unit = 'month';
      state.panMode = 'right';
      state.pinnedMs = ts;
      syncUI();
      notify();
    });

    yearSelect.addEventListener('change', () => {
      const y = Number(yearSelect.value);
      if (!Number.isFinite(y)) return;
      state.unit = 'year';
      state.panMode = 'right';
      state.pinnedMs = new Date(y, 0, 1, 0, 0, 0, 0).getTime();
      syncUI();
      notify();
    });

    pickerWrap.append(minInput, dateInput, hourSelect, monthInput, yearSelect);

    // 锁定指示徽标（点击一键返回实时）
    const pinBadge = document.createElement('button');
    pinBadge.type = 'button';
    pinBadge.className = 'scada-tw-pin-badge';
    pinBadge.textContent = '回实时';
    pinBadge.title = '当前已锁定历史时刻，点击恢复实时跟随';
    pinBadge.hidden = true;
    pinBadge.addEventListener('click', () => {
      state.pinnedMs = null;
      syncUI();
      notify();
    });

    el.append(unitSeg, navSeg, pickerWrap);

    function syncUI() {
      const now = getNow();
      const anchor = Number.isFinite(state.pinnedMs) ? state.pinnedMs : now;
      const d = new Date(anchor);

      for (const [id, btn] of unitButtons) {
        const active = id === state.unit;
        btn.classList.toggle('is-active', active);
        btn.setAttribute('aria-selected', active ? 'true' : 'false');
      }
      const isCurrent = !Number.isFinite(state.pinnedMs);
      currentBtn.classList.toggle('is-active', isCurrent);
      currentBtn.setAttribute('aria-pressed', isCurrent ? 'true' : 'false');

      minInput.hidden = state.unit !== 'minute';
      dateInput.hidden = state.unit !== 'hour' && state.unit !== 'day';
      hourSelect.hidden = state.unit !== 'hour';
      monthInput.hidden = state.unit !== 'month';
      yearSelect.hidden = state.unit !== 'year';

      if (document.activeElement !== minInput) minInput.value = formatDateTimeMinuteInput(anchor);
      if (document.activeElement !== dateInput) dateInput.value = formatDateInput(anchor);
      if (document.activeElement !== hourSelect) hourSelect.value = String(d.getHours());
      if (document.activeElement !== monthInput) monthInput.value = formatMonthInput(anchor);
      if (document.activeElement !== yearSelect) populateYearSelect(d.getFullYear());
    }

    function notify() {
      if (typeof options.onChange === 'function') {
        const snap = getState();
        options.onChange(snap, computeRange(snap, getNow()));
      }
    }

    function getState() {
      return {
        unit: state.unit,
        panMode: state.panMode,
        pinnedMs: state.pinnedMs,
      };
    }

    function setState(next = {}, { silent = false } = {}) {
      if (next.unit !== undefined) state.unit = normalizeUnit(next.unit, state.unit);
      if (next.panMode !== undefined) state.panMode = normalizePanMode(next.panMode, state.panMode);
      if ('pinnedMs' in next) {
        state.pinnedMs = Number.isFinite(next.pinnedMs) ? Number(next.pinnedMs) : null;
      }
      syncUI();
      if (!silent) notify();
    }

    function getRange(nowOverride) {
      return computeRange(state, Number.isFinite(nowOverride) ? nowOverride : getNow());
    }

    syncUI();

    return {
      el,
      getState,
      setState,
      getRange,
      syncUI,
      reset(unit = 'hour', panMode = 'right') {
        state.unit = normalizeUnit(unit, 'hour');
        state.panMode = normalizePanMode(panMode, 'right');
        state.pinnedMs = null;
        syncUI();
        notify();
      },
    };
  }

  window.ScadaTimeWindow = {
    UNITS,
    PAN_MODES,
    naturalBounds,
    shiftAnchor,
    computeRange,
    unitFromMinutes,
    create,
  };
})();
