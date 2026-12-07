/* RTDB 管理终端 · 采样点定义与实时双轴采样点曲线板
 * 参考 SCADA PointTrendHistory / point-trend.js / point-trends-page.js 设计，
 * 完整适配 RTDB 多数据库、8 套 data-theme 视觉主题与中/英/俄三语体系。
 */
window.rtdbSampleTrends = (function () {
  const MAX_POINTS = 24;
  const DEFAULT_INTERVAL_SECONDS = 1;
  const DEFAULT_RETENTION_POINTS = 10000;
  const DEFAULT_PALETTE = [
    "#2563EB", "#0D9488", "#EA580C", "#7C3AED",
    "#DC2626", "#0284C7", "#16A34A", "#CA8A04",
    "#DB2777", "#4F46E5", "#0891B2", "#65A30D"
  ];
  const INTERVAL_PRESETS = [1, 2, 5, 10, 15, 30, 60, 300];
  const RETENTION_POINT_PRESETS = [100, 500, 1000, 3000, 5000, 10000, 20000, 50000, 100000];
  const WINDOW_PRESETS_MIN = [5, 15, 30, 60, 180, 360, 720, 1440];
  const NUMERIC_OR_BOOL_TYPES = new Set([
    "int", "int8", "int16", "int32", "int64", "integer", "tinyint", "smallint", "mediumint", "bigint",
    "short", "ushort", "long", "ulong", "longlong", "ulonglong", "uchar", "schar", "byte", "word", "dword",
    "uint", "uint8", "uint16", "uint32", "uint64", "unsigned", "datetime", "timestamp",
    "float", "float32", "float64", "double", "real", "decimal", "numeric", "number",
    "bool", "boolean", "bit"
  ]);
  const BOOL_TYPES = new Set(["bool", "boolean", "bit"]);
  const BOOL_DISP_TYPES = new Set(["布尔", "bool", "boolean"]);

  const el = (id) => document.getElementById(id);
  const tr = (key, params, fallback) => {
    const i18n = window.rtdbI18n;
    if (i18n && typeof i18n.t === "function") {
      const value = i18n.t(key, params);
      if (value && value !== key) return value;
    }
    if (!fallback) return key;
    if (!params) return fallback;
    return fallback.replace(/\{(\w+)\}/g, (_, k) => (params[k] == null ? "" : String(params[k])));
  };

  function pointKey(table, key, field) {
    return JSON.stringify([String(table), Array.isArray(key) ? key : [key], String(field)]);
  }

  function getDisplayState(item) {
    if (!item || item.visible === false) return "hidden";
    return item.axis === "right" ? "right" : "left";
  }

  function applyDisplayState(item, mode) {
    if (mode === "hidden") {
      item.visible = false;
    } else if (mode === "right") {
      item.visible = true;
      item.axis = "right";
    } else {
      item.visible = true;
      item.axis = "left";
    }
  }

  function isSampleableType(dataType, dispType) {
    if (dispType && BOOL_DISP_TYPES.has(String(dispType).trim().toLowerCase())) return true;
    if (!dataType) return false;
    const normalized = String(dataType).trim().toLowerCase().replace(/\(.*\)$/, "");
    return NUMERIC_OR_BOOL_TYPES.has(normalized);
  }

  function isBoolType(dataType, dispType) {
    if (dispType && BOOL_DISP_TYPES.has(String(dispType).trim().toLowerCase())) return true;
    if (!dataType) return false;
    const normalized = String(dataType).trim().toLowerCase().replace(/\(.*\)$/, "");
    return BOOL_TYPES.has(normalized);
  }

  function defaultSettings() {
    return {
      series: [],
      view: {
        open: true,
        range_mode: "rolling",
        window_minutes: 15,
        step_seconds: 0,
        from: "",
        until: "",
        axes: {
          left: { auto: true, min: null, max: null, unit: "" },
          right: { auto: true, min: null, max: null, unit: "" }
        }
      }
    };
  }

  function clone(obj) {
    return JSON.parse(JSON.stringify(obj));
  }

  function pad2(n) {
    return String(n).padStart(2, "0");
  }

  function normalizeEpochMs(ms) {
    const num = Number(ms);
    if (!Number.isFinite(num) || num <= 0) return null;
    if (num >= 1e17) return Math.floor(num / 1e6);
    if (num >= 1e14) return Math.floor(num / 1e3);
    return Math.trunc(num);
  }

  function formatDateTimeInput(ms) {
    const norm = normalizeEpochMs(ms);
    if (norm === null) return "";
    const d = new Date(norm);
    return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}T${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
  }

  function parseDateTimeInput(text) {
    if (!text || typeof text !== "string") return null;
    const ms = Date.parse(text);
    return Number.isFinite(ms) ? ms : null;
  }

  function formatTimeShort(ms, showDate = false) {
    const norm = normalizeEpochMs(ms);
    if (norm === null) return "—";
    const d = new Date(norm);
    const hms = `${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
    if (!showDate) return hms;
    return `${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${hms}`;
  }

  function formatFullTime(ms) {
    const norm = normalizeEpochMs(ms);
    if (norm === null) return "—";
    const d = new Date(norm);
    return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}.${String(d.getMilliseconds()).padStart(3, "0")}`;
  }

  function formatNumber(value, kind) {
    if (value === null || value === undefined || !Number.isFinite(Number(value))) return "—";
    const n = Number(value);
    if (kind === "switch") return n !== 0 ? "1" : "0";
    if (Number.isInteger(n)) return String(n);
    const abs = Math.abs(n);
    if (abs >= 1000) return n.toFixed(2).replace(/\.?0+$/, "");
    if (abs >= 1) return n.toFixed(4).replace(/\.?0+$/, "");
    return n.toPrecision(4).replace(/\.?0+$/, "");
  }

  function niceTicks(minVal, maxVal, count) {
    if (!Number.isFinite(minVal) || !Number.isFinite(maxVal)) return [0, 1];
    if (minVal === maxVal) {
      const pad = minVal === 0 ? 1 : Math.abs(minVal) * 0.1;
      minVal -= pad;
      maxVal += pad;
    }
    const span = maxVal - minVal;
    const rough = span / Math.max(2, count);
    const mag = Math.pow(10, Math.floor(Math.log10(rough)));
    const norm = rough / mag;
    let step = mag;
    if (norm <= 1.2) step = 1 * mag;
    else if (norm <= 2.5) step = 2 * mag;
    else if (norm <= 5.5) step = 5 * mag;
    else step = 10 * mag;
    const start = Math.floor(minVal / step) * step;
    const end = Math.ceil(maxVal / step) * step;
    const ticks = [];
    for (let v = start; v <= end + step * 0.25; v += step) {
      ticks.push(Math.abs(v) < step * 1e-9 ? 0 : Number(v.toPrecision(10)));
      if (ticks.length > 20) break;
    }
    return ticks.length >= 2 ? ticks : [minVal, maxVal];
  }

  function themeTokens() {
    const style = getComputedStyle(document.documentElement);
    const get = (name, fallback) => (style.getPropertyValue(name) || "").trim() || fallback;
    const scheme = (style.colorScheme || "").toLowerCase();
    const dark = scheme.includes("dark");
    return {
      dark,
      bg: get("--bg-canvas", dark ? "#0B0F19" : "#F8FAFC"),
      surface: get("--bg-surface", dark ? "#111827" : "#FFFFFF"),
      text: get("--text-primary", dark ? "#F8FAFC" : "#0F172A"),
      textSecondary: get("--text-secondary", dark ? "#CBD5E1" : "#475569"),
      muted: get("--text-muted", dark ? "#94A3B8" : "#64748B"),
      border: get("--border", dark ? "rgba(255,255,255,0.10)" : "#E2E8F0"),
      grid: dark ? "rgba(148, 163, 184, 0.16)" : "rgba(100, 116, 139, 0.16)",
      accent: get("--accent", "#2563EB"),
      danger: get("--danger", "#DC2626"),
      warning: get("--warning", "#D97706"),
      fontSans: get("--font-sans", "Segoe UI, sans-serif"),
      fontMono: get("--font-mono", "Consolas, monospace")
    };
  }

  const state = {
    host: null,
    workspace: "",
    database: "",
    listVisible: false,
    chartVisible: false,
    initialized: false,
    loading: false,
    saving: false,
    historyLoaded: false,
    revision: null,
    serverOffsetMs: 0,
    lastSyncMs: 0,
    lastSampleMs: 0,
    settings: defaultSettings(),
    samples: [],        // [{ time_ms, samples: { [key]: { v, q, ok, f } } }]
    pointCounts: {},    // { [key]: 已留存点数 }
    seriesMap: new Map(), // key -> series item
    chartMuted: new Set(), // 曲线板内点击标题临时隐藏的曲线 key 集合
    lastNotifiedSeriesSig: "",
    focusedKey: null,
    error: "",
    pollTimer: null,
    wheelTimer: null,
    syncSeq: 0,
    syncAbort: null,
    hoverRaf: null,
    chartCache: null,
    hover: null,        // { x, y, timeMs, canvasX }
    brush: null,        // { startX, curX } 框选放大区间
    plotBox: null,      // { padLeft, padTop, plotW, plotH, startMs, endMs }
    legendHits: [],     // [{ key, x, y, w, h, overflow }]
    contextSeriesKey: null,
    addDialog: {
      tables: [],
      schema: null,
      rows: [],
      loadingRows: false
    }
  };

  function isChartPanelDisplayed() {
    return state.chartVisible && !document.documentElement.classList.contains("chart-collapsed");
  }
  function isAnyVisible() {
    return state.listVisible || isChartPanelDisplayed();
  }

  function apiUrl(path, extraParams) {
    const params = new URLSearchParams();
    if (state.workspace) params.set("workspace", state.workspace);
    if (state.database) params.set("database", state.database);
    if (extraParams) {
      for (const [k, v] of Object.entries(extraParams)) {
        if (v !== undefined && v !== null && v !== "") params.set(k, String(v));
      }
    }
    const qs = params.toString();
    return qs ? `${path}?${qs}` : path;
  }

  async function apiFetch(path, { method = "GET", body, headers, params, signal } = {}) {
    const init = {
      method,
      headers: { Accept: "application/json", ...(headers || {}) }
    };
    if (signal) init.signal = signal;
    if (body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(body);
    }
    const resp = await fetch(apiUrl(path, params), init);
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      const error = new Error(data.error || `HTTP ${resp.status}`);
      error.status = resp.status;
      error.details = data.details;
      throw error;
    }
    return data;
  }

  function rebuildSeriesMap() {
    state.seriesMap.clear();
    for (const item of state.settings.series || []) {
      state.seriesMap.set(item.key, item);
    }
  }

  function applyServerPayload(payload, { incremental = false, clientMidMs = Date.now() } = {}) {
    if (!payload || typeof payload !== "object") return;
    if (payload.settings) {
      state.settings = payload.settings;
      rebuildSeriesMap();
    }
    if (payload.revision !== undefined) {
      state.revision = payload.revision;
    }
    if (Number.isFinite(payload.server_time_ms)) {
      state.serverOffsetMs = Math.round(payload.server_time_ms - clientMidMs);
    }
    if (payload.point_counts && typeof payload.point_counts === "object") {
      state.pointCounts = payload.point_counts;
    }
    const incoming = Array.isArray(payload.samples) ? payload.samples : [];
    if (!incremental) {
      state.samples = incoming;
    } else if (incoming.length) {
      const byTime = new Map(state.samples.map((s) => [s.time_ms, s]));
      for (const item of incoming) {
        const prev = byTime.get(item.time_ms);
        if (prev) {
          byTime.set(item.time_ms, { time_ms: item.time_ms, samples: { ...prev.samples, ...item.samples } });
        } else {
          byTime.set(item.time_ms, item);
        }
      }
      state.samples = [...byTime.values()].sort((a, b) => a.time_ms - b.time_ms);
      if (state.samples.length > 7200) {
        state.samples = state.samples.slice(state.samples.length - 7200);
      }
    }
    state.lastSampleMs = state.samples.length ? state.samples[state.samples.length - 1].time_ms : 0;
    state.lastSyncMs = Date.now();
    state.error = "";
  }

  function notifyHostSeriesChanged(force = false) {
    const series = state.settings.series || [];
    const sig = JSON.stringify([
      state.database,
      series.map((s) => [s.key, s.color, s.axis, s.visible !== false])
    ]);
    updateTabBadge();
    if (!force && sig === state.lastNotifiedSeriesSig) return;
    state.lastNotifiedSeriesSig = sig;
    if (state.host && typeof state.host.onSeriesChange === "function") {
      state.host.onSeriesChange(series);
    }
  }

  function updateTabBadge() {
    const badge = el("sample-trends-badge");
    if (!badge) return;
    const shownCount = (state.settings.series || []).filter((s) => s.visible !== false).length;
    badge.textContent = shownCount > 0 ? String(shownCount) : "";
    badge.hidden = shownCount === 0;
  }

  async function syncFromServer({ configOnly = false, incremental = false } = {}) {
    if (!state.database) {
      state.syncAbort?.abort();
      state.syncAbort = null;
      state.syncSeq += 1;
      state.loading = false;
      state.settings = defaultSettings();
      state.samples = [];
      state.revision = null;
      state.historyLoaded = false;
      state.chartCache = null;
      rebuildSeriesMap();
      notifyHostSeriesChanged();
      renderAll();
      return;
    }
    state.syncAbort?.abort();
    const controller = typeof AbortController === "function" ? new AbortController() : null;
    state.syncAbort = controller;
    const seq = ++state.syncSeq;
    state.loading = true;
    const targetDb = state.database;
    const targetWs = state.workspace;
    try {
      const afterMs = configOnly
        ? 9999999999999
        : (incremental && state.historyLoaded ? state.lastSampleMs : 0);
      const reqStart = Date.now();
      const payload = await apiFetch("/api/manage/sample-trends", {
        params: { after_ms: afterMs },
        signal: controller?.signal
      });
      const clientMidMs = Math.round((reqStart + Date.now()) / 2);
      if (seq !== state.syncSeq || targetDb !== state.database || targetWs !== state.workspace) return;
      if (configOnly) {
        // 仅同步配置与最新修订号，不覆盖尚未加载的历史样本。
        if (payload.settings) {
          state.settings = payload.settings;
          rebuildSeriesMap();
        }
        if (payload.revision !== undefined) state.revision = payload.revision;
        if (Number.isFinite(payload.server_time_ms)) state.serverOffsetMs = Math.round(payload.server_time_ms - clientMidMs);
        state.error = "";
      } else {
        applyServerPayload(payload, { incremental: incremental && state.historyLoaded, clientMidMs });
        state.historyLoaded = true;
      }
      state.chartCache = null;
      notifyHostSeriesChanged();
      renderAll();
    } catch (error) {
      if (error && error.name === "AbortError") return;
      if (seq !== state.syncSeq || targetDb !== state.database || targetWs !== state.workspace) return;
      state.error = error.message || String(error);
      renderStatus();
    } finally {
      if (seq === state.syncSeq) {
        if (state.syncAbort === controller) state.syncAbort = null;
        state.loading = false;
        scheduleNextPoll();
      }
    }
  }

  async function saveSettings(nextSettings, { silent = false } = {}) {
    if (!state.database) throw new Error(tr("st.noDatabase", null, "请先选择数据库"));
    if (state.saving) return null;
    const targetDb = state.database;
    const targetWs = state.workspace;
    state.saving = true;
    renderToolbarDisabled();
    try {
      const headers = {};
      if (state.revision) headers["If-Match"] = state.revision;
      const payload = await apiFetch("/api/manage/sample-trends", {
        method: "PUT",
        body: nextSettings,
        headers
      });
      if (targetDb !== state.database || targetWs !== state.workspace) return null;
      applyServerPayload(payload, { incremental: false });
      state.historyLoaded = true;
      state.chartCache = null;
      notifyHostSeriesChanged();
      renderAll();
      if (!silent && state.host?.notice) {
        state.host.notice(tr("st.savedNotice", null, "采样点配置已保存"));
      }
      return payload;
    } catch (error) {
      if (targetDb !== state.database || targetWs !== state.workspace) return null;
      if (error.status === 409 && error.details) {
        applyServerPayload(error.details, { incremental: false });
        state.historyLoaded = true;
        state.chartCache = null;
        notifyHostSeriesChanged();
        renderAll();
      }
      state.error = error.message || String(error);
      renderStatus();
      if (state.host?.notice) state.host.notice(state.error, true);
      throw error;
    } finally {
      state.saving = false;
      renderToolbarDisabled();
      scheduleNextPoll();
    }
  }

  function stopPolling() {
    if (state.pollTimer) {
      clearTimeout(state.pollTimer);
      state.pollTimer = null;
    }
  }

  function scheduleNextPoll() {
    stopPolling();
    if (!isAnyVisible() || document.hidden || !state.database) return;
    const series = state.settings.series || [];
    if (!series.length) return;
    const minIntervalSec = Math.min(...series.map((s) => Math.max(1, Number(s.interval_seconds) || DEFAULT_INTERVAL_SECONDS)));
    const intervalMs = Math.max(1000, minIntervalSec * 1000);
    state.pollTimer = setTimeout(() => {
      void syncFromServer({ incremental: true });
    }, intervalMs);
  }

  /* ==================== 上半区：采样点定义列表与周期/留存设置 ==================== */
  function latestReadingFor(key) {
    for (let i = state.samples.length - 1; i >= 0; i -= 1) {
      const slot = state.samples[i];
      const item = slot.samples?.[key];
      if (item !== undefined) {
        return { time_ms: slot.time_ms, ...item };
      }
    }
    return null;
  }

  function renderToolbarDisabled() {
    const hasDb = Boolean(state.database);
    const hasSeries = (state.settings.series || []).length > 0;
    const busy = !hasDb || state.saving;
    const addBtn = el("st-add-btn");
    if (addBtn) addBtn.disabled = busy || (state.settings.series || []).length >= MAX_POINTS;
    for (const id of ["st-batch-left", "st-batch-hide", "st-export-plan", "st-clear-all"]) {
      const btn = el(id);
      if (btn) btn.disabled = busy || !hasSeries;
    }
    const impBtn = el("st-import-plan");
    if (impBtn) impBtn.disabled = busy;
  }

  function syncPolicyControls() {
    // 采样周期与后台留存点数已调整为各采样点行内独立定义
  }

  let stTimeWindow = null;

  function ensureStTimeWindow() {
    if (stTimeWindow || !window.ScadaTimeWindow) return stTimeWindow;
    const host = el("st-time-window");
    if (!host) return null;
    stTimeWindow = window.ScadaTimeWindow.create({
      unit: "hour",
      panMode: "right",
      getNow: () => Date.now() + state.serverOffsetMs,
      onChange: (twState, range) => {
        const next = clone(state.settings);
        next.view.tw_unit = twState.unit;
        next.view.tw_pan_mode = twState.panMode;
        next.view.tw_pinned_ms = twState.pinnedMs;
        next.view.range_mode = Number.isFinite(twState.pinnedMs) ? "fixed" : "rolling";
        next.view.window_minutes = Math.max(1, Math.round(range.span / 60000));
        next.view.from = formatDateTimeInput(range.start);
        next.view.until = formatDateTimeInput(range.end);
        state.customZoomBounds = null;
        void saveSettings(next, { silent: true });
      },
    });
    host.replaceChildren(stTimeWindow.el);
    return stTimeWindow;
  }

  function syncViewControls() {
    const view = state.settings.view || defaultSettings().view;
    const tw = ensureStTimeWindow();
    if (tw) {
      const fallbackUnit = window.ScadaTimeWindow
        ? window.ScadaTimeWindow.unitFromMinutes(view.window_minutes || 60)
        : "hour";
      tw.setState({
        unit: view.tw_unit || fallbackUnit,
        panMode: view.tw_pan_mode || "right",
        pinnedMs: Number.isFinite(view.tw_pinned_ms) ? view.tw_pinned_ms : null,
      }, { silent: true });
    }
    const stepEl = el("st-step-seconds");
    if (stepEl && document.activeElement !== stepEl) stepEl.value = String(view.step_seconds || 0);
  }

  function syncSelectOptions(selectEl, values, formatter, currentVal) {
    const sorted = values.includes(currentVal) ? values : [...values, currentVal].sort((a, b) => a - b);
    const sig = sorted.join(",");
    if (selectEl.dataset.optionsSig !== sig) {
      selectEl.textContent = "";
      for (const v of sorted) {
        const opt = document.createElement("option");
        opt.value = String(v);
        opt.textContent = formatter(v);
        selectEl.appendChild(opt);
      }
      selectEl.dataset.optionsSig = sig;
    }
    if (document.activeElement !== selectEl && selectEl.value !== String(currentVal)) {
      selectEl.value = String(currentVal);
    }
  }

  function createPointRow(item) {
    const row = document.createElement("tr");
    row.dataset.seriesKey = item.key;

    // 1. 颜色标识 + 名称
    const tdName = document.createElement("td");
    tdName.className = "st-col-name";
    const dot = document.createElement("span");
    dot.className = "st-color-dot";
    const nameSpan = document.createElement("span");
    nameSpan.className = "st-name-text";
    tdName.append(dot, nameSpan);
    row.appendChild(tdName);

    // 2. 表名 · 字段
    const tdTarget = document.createElement("td");
    tdTarget.className = "st-mono st-col-target";
    row.appendChild(tdTarget);

    // 3. 主键值
    const tdKey = document.createElement("td");
    tdKey.className = "st-mono st-col-key";
    row.appendChild(tdKey);

    // 4. 类型（数值 / 布尔）
    const tdKind = document.createElement("td");
    const pill = document.createElement("span");
    pill.className = "st-kind-pill";
    tdKind.appendChild(pill);
    row.appendChild(tdKind);

    // 5. 独立采样周期（秒）
    const tdInterval = document.createElement("td");
    const intervalSel = document.createElement("select");
    intervalSel.className = "st-inline-select st-sel-interval";
    intervalSel.addEventListener("change", () => {
      const next = clone(state.settings);
      const target = next.series.find((s) => s.key === item.key);
      if (target) target.interval_seconds = Math.max(1, Number(intervalSel.value) || DEFAULT_INTERVAL_SECONDS);
      void saveSettings(next, { silent: true });
    });
    tdInterval.appendChild(intervalSel);
    row.appendChild(tdInterval);

    // 6. 独立后台留存（点数）
    const tdRet = document.createElement("td");
    const retWrap = document.createElement("span");
    retWrap.className = "st-ret-cell";
    const retSel = document.createElement("select");
    retSel.className = "st-inline-select st-sel-retention";
    retSel.addEventListener("change", () => {
      const next = clone(state.settings);
      const target = next.series.find((s) => s.key === item.key);
      if (target) target.retention_points = Math.max(10, Number(retSel.value) || DEFAULT_RETENTION_POINTS);
      void saveSettings(next, { silent: true });
    });
    const storedSpan = document.createElement("span");
    storedSpan.className = "st-ret-stored";
    retWrap.append(retSel, storedSpan);
    tdRet.appendChild(retWrap);
    row.appendChild(tdRet);

    // 7. 最近采样值 & 时间
    const tdVal = document.createElement("td");
    tdVal.className = "st-num st-col-val";
    row.appendChild(tdVal);

    const tdTime = document.createElement("td");
    tdTime.className = "st-num muted st-col-time";
    row.appendChild(tdTime);

    // 8. 曲线板显示状态（隐藏 / 左轴显示 / 右轴显示）与操作
    const tdAct = document.createElement("td");
    tdAct.className = "st-col-actions";
    const displaySelect = document.createElement("select");
    displaySelect.className = "st-inline-axis st-sel-display";
    for (const val of ["hidden", "left", "right"]) {
      const opt = document.createElement("option");
      opt.value = val;
      displaySelect.appendChild(opt);
    }
    displaySelect.addEventListener("change", () => {
      const next = clone(state.settings);
      const target = next.series.find((s) => s.key === item.key);
      if (target) applyDisplayState(target, displaySelect.value);
      if (displaySelect.value !== "hidden") state.chartMuted.delete(item.key);
      void saveSettings(next, { silent: true });
    });

    const btnFocus = document.createElement("button");
    btnFocus.type = "button";
    btnFocus.className = "secondary small st-btn-locate";
    btnFocus.addEventListener("click", () => {
      const current = state.seriesMap.get(item.key);
      state.focusedKey = item.key;
      state.chartMuted.delete(item.key);
      if (current && current.visible === false) {
        const next = clone(state.settings);
        const target = next.series.find((s) => s.key === item.key);
        if (target) applyDisplayState(target, target.axis === "right" ? "right" : "left");
        void saveSettings(next, { silent: true });
      }
      if (state.host?.openSampleChart) state.host.openSampleChart();
      renderPointList();
      requestAnimationFrame(drawChart);
    });

    const btnRemove = document.createElement("button");
    btnRemove.type = "button";
    btnRemove.className = "danger-outline small st-btn-remove";
    btnRemove.addEventListener("click", () => void confirmAndRemoveSeries(item.key));

    tdAct.append(displaySelect, btnFocus, btnRemove);
    row.appendChild(tdAct);
    return row;
  }

  function patchPointRow(row, item) {
    const reading = latestReadingFor(item.key);
    row.classList.toggle("is-focused", state.focusedKey === item.key);

    const dot = row.querySelector(".st-color-dot");
    if (dot && dot.style.background !== item.color) dot.style.background = item.color;

    const nameText = item.unit ? `${item.name} (${item.unit})` : item.name;
    const nameSpan = row.querySelector(".st-name-text");
    if (nameSpan && nameSpan.textContent !== nameText) {
      nameSpan.textContent = nameText;
      nameSpan.title = item.name;
    }

    const targetText = `${item.point.table}.${item.point.field}`;
    const tdTarget = row.querySelector(".st-col-target");
    if (tdTarget && tdTarget.textContent !== targetText) tdTarget.textContent = targetText;

    const keyText = item.point.key.join(", ");
    const tdKey = row.querySelector(".st-col-key");
    if (tdKey && tdKey.textContent !== keyText) tdKey.textContent = keyText;

    const pill = row.querySelector(".st-kind-pill");
    if (pill) {
      const kindClass = `st-kind-pill is-${item.kind}`;
      if (pill.className !== kindClass) pill.className = kindClass;
      const kindLabel = item.kind === "switch"
        ? tr("st.kindSwitch", null, "布尔")
        : tr("st.kindAnalog", null, "数值");
      if (pill.textContent !== kindLabel) pill.textContent = kindLabel;
    }

    const intervalSel = row.querySelector(".st-sel-interval");
    if (intervalSel) {
      intervalSel.ariaLabel = tr("st.colInterval", null, "采样周期(秒)");
      const curInterval = Math.max(1, Number(item.interval_seconds) || DEFAULT_INTERVAL_SECONDS);
      syncSelectOptions(intervalSel, INTERVAL_PRESETS, (sec) => `${sec}s`, curInterval);
    }

    const retSel = row.querySelector(".st-sel-retention");
    const curRet = Math.max(10, Number(item.retention_points) || DEFAULT_RETENTION_POINTS);
    if (retSel) {
      retSel.ariaLabel = tr("st.colRetentionPts", null, "后台留存(点数)");
      syncSelectOptions(retSel, RETENTION_POINT_PRESETS, (pts) => String(pts), curRet);
    }

    const storedSpan = row.querySelector(".st-ret-stored");
    if (storedSpan) {
      const storedCount = Number(state.pointCounts?.[item.key] || 0);
      const storedText = `(${storedCount})`;
      if (storedSpan.textContent !== storedText) {
        storedSpan.textContent = storedText;
        storedSpan.title = `${storedCount} / ${curRet}`;
      }
    }

    const tdVal = row.querySelector(".st-col-val");
    if (tdVal) {
      let valText = "—";
      let valMuted = false;
      let valWarn = false;
      if (!reading) {
        valMuted = true;
      } else if (!reading.ok) {
        valText = reading.f
          ? tr("st.invalidVal", null, "无效")
          : tr("st.missingVal", null, "缺失");
        valWarn = true;
      } else {
        valText = item.unit
          ? `${formatNumber(reading.v, item.kind)} ${item.unit}`
          : formatNumber(reading.v, item.kind);
      }
      if (tdVal.textContent !== valText) tdVal.textContent = valText;
      tdVal.classList.toggle("muted", valMuted);
      tdVal.classList.toggle("st-val-warn", valWarn);
    }

    const tdTime = row.querySelector(".st-col-time");
    if (tdTime) {
      const timeText = reading ? formatTimeShort(reading.time_ms, false) : "—";
      if (tdTime.textContent !== timeText) {
        tdTime.textContent = timeText;
        tdTime.title = reading ? formatFullTime(reading.time_ms) : "";
      }
    }

    const displaySelect = row.querySelector(".st-sel-display");
    if (displaySelect) {
      displaySelect.ariaLabel = tr("st.colDisplay", null, "曲线板显示");
      const labels = {
        hidden: tr("st.stateHidden", null, "隐藏"),
        left: tr("st.stateLeft", null, "左轴显示"),
        right: tr("st.stateRight", null, "右轴显示")
      };
      for (const opt of displaySelect.options) {
        const txt = labels[opt.value];
        if (txt && opt.textContent !== txt) opt.textContent = txt;
      }
      const mode = getDisplayState(item);
      if (document.activeElement !== displaySelect && displaySelect.value !== mode) {
        displaySelect.value = mode;
      }
    }

    const btnFocus = row.querySelector(".st-btn-locate");
    const locateLabel = tr("st.btnLocate", null, "定位");
    if (btnFocus && btnFocus.textContent !== locateLabel) btnFocus.textContent = locateLabel;

    const btnRemove = row.querySelector(".st-btn-remove");
    const removeLabel = tr("st.btnRemove", null, "移除");
    if (btnRemove && btnRemove.textContent !== removeLabel) btnRemove.textContent = removeLabel;
  }

  function renderPointList() {
    const tbody = el("st-list-body");
    const countEl = el("st-point-count");
    const series = state.settings.series || [];
    if (countEl) countEl.textContent = `${series.length} / ${MAX_POINTS}`;
    renderToolbarDisabled();
    if (!tbody) return;

    if (!state.database || !series.length) {
      const msg = !state.database
        ? tr("st.noDatabase", null, "请先选择数据库")
        : tr("st.emptyList", null, "尚未定义采样点：点击上方“＋ 添加采样点”，或在“结果展示”表格中右键数值/布尔单元格设为采样点。");
      const existingEmpty = tbody.querySelector("tr.st-empty-row td");
      if (existingEmpty && tbody.children.length === 1) {
        if (existingEmpty.textContent !== msg) existingEmpty.textContent = msg;
        return;
      }
      tbody.textContent = "";
      const trEl = document.createElement("tr");
      trEl.className = "st-empty-row";
      const td = document.createElement("td");
      td.colSpan = 9;
      td.className = "st-list-empty";
      td.textContent = msg;
      trEl.appendChild(td);
      tbody.appendChild(trEl);
      return;
    }

    // 清除可能存在的空状态行
    const emptyRow = tbody.querySelector("tr.st-empty-row");
    if (emptyRow) emptyRow.remove();

    // 复用已有行 DOM，按 key 精确增删与原地更新，绝不销毁正在操作的下拉框
    const existingRows = new Map();
    for (const trEl of [...tbody.children]) {
      if (trEl.dataset.seriesKey) existingRows.set(trEl.dataset.seriesKey, trEl);
      else trEl.remove();
    }

    const activeKeys = new Set(series.map((s) => s.key));
    for (const [key, trEl] of existingRows) {
      if (!activeKeys.has(key)) {
        trEl.remove();
        existingRows.delete(key);
      }
    }

    for (let i = 0; i < series.length; i += 1) {
      const item = series[i];
      let row = existingRows.get(item.key);
      if (!row) {
        row = createPointRow(item);
        existingRows.set(item.key, row);
      }
      patchPointRow(row, item);
      const currentAtIndex = tbody.children[i];
      if (currentAtIndex !== row) {
        tbody.insertBefore(row, currentAtIndex || null);
      }
    }
  }

  function renderStatus() {
    const rangeEl = el("st-range-text");
    const statusEl = el("st-status-text");
    const errEl = el("st-error-text");
    const bounds = computeTimeBounds();
    if (rangeEl) {
      const showDate = (bounds.endMs - bounds.startMs) >= 12 * 3600 * 1000;
      rangeEl.textContent = `${formatTimeShort(bounds.startMs, showDate)} ~ ${formatTimeShort(bounds.endMs, showDate)}`;
    }
    if (statusEl) {
      const count = state.samples.length;
      const points = (state.settings.series || []).length;
      const syncText = state.lastSyncMs ? formatTimeShort(state.lastSyncMs, false) : "—";
      statusEl.textContent = tr(
        "st.statusLine",
        { points, count, sync: syncText },
        `${points} 个采样点 · ${count} 帧 · 更新 ${syncText}`
      );
    }
    if (errEl) {
      errEl.textContent = state.error || "";
      errEl.hidden = !state.error;
    }
  }

  function renderAll() {
    syncPolicyControls();
    syncViewControls();
    renderPointList();
    renderStatus();
    if (state.chartVisible) requestAnimationFrame(drawChart);
  }

  /* ==================== 时间窗口与采样对齐 ==================== */
  function computeTimeBounds() {
    if (state.customZoomBounds) return state.customZoomBounds;
    const view = state.settings.view || defaultSettings().view;
    const nowMs = Date.now() + state.serverOffsetMs;
    const tw = ensureStTimeWindow();
    if (tw) {
      const st = tw.getState();
      const anchorNow = !Number.isFinite(st.pinnedMs) && state.lastSampleMs > nowMs ? state.lastSampleMs : nowMs;
      const r = tw.getRange(anchorNow);
      return { startMs: r.start, endMs: r.end };
    }
    const winMs = Math.max(1, view.window_minutes || 15) * 60 * 1000;
    if (view.range_mode === "fixed") {
      const fromMs = parseDateTimeInput(view.from);
      const untilMs = parseDateTimeInput(view.until);
      if (fromMs !== null && untilMs !== null && untilMs > fromMs) {
        return { startMs: fromMs, endMs: untilMs };
      }
    }
    const anchorMs = state.lastSampleMs > nowMs ? state.lastSampleMs : nowMs;
    return { startMs: anchorMs - winMs, endMs: anchorMs };
  }

  function alignedSamples(startMs, endMs) {
    const stepSec = (state.settings.view && state.settings.view.step_seconds) || 0;
    const inRange = state.samples.filter((s) => s.time_ms >= startMs - 60000 && s.time_ms <= endMs + 60000);
    if (!stepSec || !inRange.length) return inRange;
    const stepMs = stepSec * 1000;
    const buckets = new Map();
    for (const slot of inRange) {
      const bucket = Math.floor(slot.time_ms / stepMs) * stepMs;
      buckets.set(bucket, { time_ms: bucket, samples: slot.samples });
    }
    return [...buckets.values()].sort((a, b) => a.time_ms - b.time_ms);
  }

  /* ==================== Canvas 双轴曲线板绘制 ==================== */
  function computeAxisBounds(seriesList, slots, axisName, startMs, endMs) {
    const viewAxes = state.settings.view?.axes || {};
    const cfg = viewAxes[axisName] || { auto: true, min: null, max: null, unit: "" };
    if (!cfg.auto && cfg.min !== null && cfg.max !== null && cfg.max > cfg.min) {
      return { min: cfg.min, max: cfg.max, unit: cfg.unit || "" };
    }
    let minVal = Infinity;
    let maxVal = -Infinity;
    let allSwitch = seriesList.length > 0;
    for (const item of seriesList) {
      if (item.kind !== "switch") allSwitch = false;
      for (const slot of slots) {
        if (slot.time_ms < startMs || slot.time_ms > endMs) continue;
        const point = slot.samples?.[item.key];
        if (!point || !point.ok || !Number.isFinite(point.v)) continue;
        if (point.v < minVal) minVal = point.v;
        if (point.v > maxVal) maxVal = point.v;
      }
    }
    if (!Number.isFinite(minVal) || !Number.isFinite(maxVal)) {
      return allSwitch
        ? { min: -0.1, max: 1.1, unit: cfg.unit || "" }
        : { min: 0, max: 100, unit: cfg.unit || "" };
    }
    if (allSwitch) {
      return { min: -0.1, max: 1.15, unit: cfg.unit || "" };
    }
    if (minVal === maxVal) {
      const pad = minVal === 0 ? 1 : Math.abs(minVal) * 0.12;
      minVal -= pad;
      maxVal += pad;
    } else {
      const pad = (maxVal - minVal) * 0.08;
      minVal -= pad;
      maxVal += pad;
    }
    if (!cfg.auto && cfg.min !== null) minVal = cfg.min;
    if (!cfg.auto && cfg.max !== null) maxVal = cfg.max;
    if (maxVal <= minVal) maxVal = minVal + 1;
    return { min: minVal, max: maxVal, unit: cfg.unit || inferUnit(seriesList) };
  }

  function inferUnit(seriesList) {
    const units = new Set(seriesList.map((s) => s.unit).filter(Boolean));
    return units.size === 1 ? [...units][0] : "";
  }

  let lastStatsBarSig = "";
  function renderStatsBar(visibleSeries, perSeriesPoints) {
    const bar = el("st-stats-bar");
    if (!bar) return;
    if (!visibleSeries || !visibleSeries.length) {
      if (!bar.hidden) { bar.hidden = true; bar.textContent = ""; lastStatsBarSig = ""; }
      return;
    }
    const entries = [];
    for (const s of visibleSeries) {
      const info = perSeriesPoints?.get(s.key);
      const pts = info?.validPts || [];
      if (!pts.length) continue;
      let min = Infinity, max = -Infinity, sum = 0;
      for (const p of pts) {
        if (p.v < min) min = p.v;
        if (p.v > max) max = p.v;
        sum += p.v;
      }
      const last = pts[pts.length - 1].v;
      const prev = pts.length >= 2 ? pts[pts.length - 2].v : last;
      const delta = last - prev;
      const avg = sum / pts.length;
      const fmt = (v) => Number.isFinite(v) ? (Math.abs(v) >= 10000 ? v.toFixed(1) : Number(v.toPrecision(5)).toString()) : "—";
      const deltaStr = delta === 0 ? "0" : `${delta > 0 ? "+" : ""}${fmt(delta)}`;
      entries.push({
        key: s.key,
        name: s.name || s.field,
        color: s.color,
        unit: s.unit || "",
        last: fmt(last),
        min: fmt(min),
        max: fmt(max),
        avg: fmt(avg),
        delta: deltaStr,
        deltaSign: delta > 0 ? 1 : delta < 0 ? -1 : 0
      });
    }
    if (!entries.length) {
      if (!bar.hidden) { bar.hidden = true; bar.textContent = ""; lastStatsBarSig = ""; }
      return;
    }
    const sig = entries.map((e) => `${e.key}:${e.last}:${e.min}:${e.max}:${e.avg}:${e.delta}`).join("|");
    if (sig === lastStatsBarSig && !bar.hidden) return;
    lastStatsBarSig = sig;
    bar.hidden = false;
    bar.textContent = "";
    for (const e of entries) {
      const chip = document.createElement("span");
      chip.className = "st-stat-chip";
      chip.title = `${e.name} | ${tr("st.statLatest", null, "最新")}: ${e.last}${e.unit} · ${tr("st.statMin", null, "最小")}: ${e.min} · ${tr("st.statMax", null, "最大")}: ${e.max} · ${tr("st.statAvg", null, "均值")}: ${e.avg} · Δ: ${e.delta}`;
      const dot = document.createElement("i");
      dot.className = "st-stat-dot";
      dot.style.background = e.color;
      const nm = document.createElement("b");
      nm.textContent = e.name;
      const val = document.createElement("span");
      val.className = "st-stat-val";
      val.textContent = `${e.last}${e.unit}`;
      const d = document.createElement("span");
      d.className = `st-stat-delta${e.deltaSign > 0 ? " is-up" : e.deltaSign < 0 ? " is-down" : ""}`;
      d.textContent = `Δ${e.delta}`;
      const rng = document.createElement("span");
      rng.className = "st-stat-rng";
      rng.textContent = `[${e.min} / ${e.avg} / ${e.max}]`;
      chip.append(dot, nm, val, d, rng);
      bar.appendChild(chip);
    }
  }

  function scheduleHoverDraw() {
    if (state.hoverRaf !== null) return;
    state.hoverRaf = requestAnimationFrame(() => {
      state.hoverRaf = null;
      drawChart(true);
    });
  }

  function drawChartOverlay(ctx, tokens, cache) {
    const { padLeft, padTop, plotW, plotH, startMs, endMs, visibleSeries, perSeriesPoints } = cache;
    ctx.save();
    ctx.beginPath();
    ctx.rect(padLeft, padTop, plotW, plotH);
    ctx.clip();

    // 3.5 绘制拖拽框选缩放遮罩
    if (state.brush && Math.abs(state.brush.curX - state.brush.startX) >= 4) {
      const bx1 = Math.max(padLeft, Math.min(padLeft + plotW, Math.min(state.brush.startX, state.brush.curX)));
      const bx2 = Math.max(padLeft, Math.min(padLeft + plotW, Math.max(state.brush.startX, state.brush.curX)));
      ctx.save();
      ctx.fillStyle = tokens.dark ? "rgba(56, 189, 248, 0.18)" : "rgba(37, 99, 235, 0.14)";
      ctx.strokeStyle = tokens.accent;
      ctx.lineWidth = 1;
      ctx.fillRect(bx1, padTop, bx2 - bx1, plotH);
      ctx.setLineDash([4, 3]);
      ctx.beginPath();
      ctx.moveTo(Math.round(bx1) + 0.5, padTop);
      ctx.lineTo(Math.round(bx1) + 0.5, padTop + plotH);
      ctx.moveTo(Math.round(bx2) + 0.5, padTop);
      ctx.lineTo(Math.round(bx2) + 0.5, padTop + plotH);
      ctx.stroke();
      ctx.restore();
    }

    // 4. 悬停十字准星与各曲线独立最近样本高亮（兼容不同采样周期同屏悬停）
    let tooltipLines = null;
    if (state.hover && state.hover.x >= padLeft && state.hover.x <= padLeft + plotW
        && state.hover.y >= padTop && state.hover.y <= padTop + plotH) {
      const hoverMs = startMs + ((state.hover.x - padLeft) / plotW) * (endMs - startMs);
      const cursorX = state.hover.x;

      ctx.strokeStyle = tokens.muted;
      ctx.lineWidth = 1;
      ctx.setLineDash([4, 3]);
      ctx.beginPath();
      ctx.moveTo(Math.round(cursorX) + 0.5, padTop);
      ctx.lineTo(Math.round(cursorX) + 0.5, padTop + plotH);
      ctx.stroke();
      ctx.setLineDash([]);

      tooltipLines = { time: formatFullTime(hoverMs), items: [] };
      for (const s of visibleSeries) {
        const entry = perSeriesPoints.get(s.key);
        const nearestPt = entry ? findNearestPoint(entry.validPts, hoverMs, entry.gapLimitMs) : null;
        let valText = "—";
        if (nearestPt) {
          valText = s.unit ? `${formatNumber(nearestPt.v, s.kind)} ${s.unit}` : formatNumber(nearestPt.v, s.kind);
          ctx.fillStyle = tokens.surface;
          ctx.strokeStyle = s.color;
          ctx.lineWidth = 2;
          ctx.beginPath();
          ctx.arc(nearestPt.x, nearestPt.y, 4, 0, Math.PI * 2);
          ctx.fill();
          ctx.stroke();
        }
        tooltipLines.items.push({ color: s.color || tokens.accent, name: s.name, value: valText });
      }
    }

    ctx.restore();

    if (tooltipLines) {
      showTooltip(tooltipLines, {
        x: state.hover.x,
        y: state.hover.y,
        left: padLeft,
        right: padLeft + plotW,
        top: padTop,
        bottom: padTop + plotH,
      });
    } else {
      hideTooltip();
    }
  }

  function drawChart(overlayOnly = false) {
    if (!isChartPanelDisplayed()) return;
    const canvas = el("st-canvas");
    const wrap = el("st-chart-wrap");
    const emptyEl = el("st-chart-empty");
    if (!canvas || !wrap) return;

    const rect = wrap.getBoundingClientRect();
    if (rect.width < 20 || rect.height < 20) return;

    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const width = Math.floor(rect.width);
    const height = Math.floor(rect.height);
    const pixelW = Math.floor(width * dpr);
    const pixelH = Math.floor(height * dpr);
    const themeKey = `${document.documentElement.dataset.theme || ""}|${window.rtdbI18n?.getLang?.() || "zh-CN"}`;

    if (overlayOnly === true && state.chartCache
        && state.chartCache.pixelW === pixelW
        && state.chartCache.pixelH === pixelH
        && state.chartCache.themeKey === themeKey) {
      const ctx = canvas.getContext("2d");
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.drawImage(state.chartCache.canvas, 0, 0);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      drawChartOverlay(ctx, state.chartCache.tokens, state.chartCache);
      return;
    }

    const allSeries = state.settings.series || [];
    const boardSeries = allSeries.filter((s) => s.visible !== false);
    // 清理已移出曲线板的 muted key
    for (const k of [...state.chartMuted]) {
      if (!boardSeries.some((s) => s.key === k)) state.chartMuted.delete(k);
    }
    const visibleSeries = boardSeries.filter((s) => !state.chartMuted.has(s.key));
    state.legendHits = [];

    if (!allSeries.length) {
      state.chartCache = null;
      if (emptyEl) {
        emptyEl.textContent = tr("st.chartEmpty", null, "添加采样点后，后台将按设定周期自动记录并在此实时绘制双轴趋势曲线。");
        emptyEl.hidden = false;
      }
      hideTooltip();
      renderStatsBar([], null);
    } else if (!boardSeries.length) {
      state.chartCache = null;
      if (emptyEl) {
        emptyEl.textContent = tr("st.chartNoneVisible", null, "当前暂无显示的采样曲线，请在表格右键或“采样点定义”中选择“左轴显示”或“右轴显示”。");
        emptyEl.hidden = false;
      }
      hideTooltip();
      renderStatsBar([], null);
    }

    if (canvas.width !== pixelW || canvas.height !== pixelH) {
      canvas.width = pixelW;
      canvas.height = pixelH;
    }

    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const tokens = themeTokens();

    ctx.fillStyle = tokens.bg;
    ctx.fillRect(0, 0, width, height);

    if (!allSeries.length || !boardSeries.length) return;

    // 1. 绘制顶部流式曲线标题（点击即时切换显示/隐藏，颜色与文字同步反馈）
    const legendTop = 8;
    let legendX = 12;
    let legendY = legendTop;
    const legendRowH = 22;
    const maxLegendY = legendTop + legendRowH; // 最多 2 行，超出折叠为 +N
    ctx.font = `12px ${tokens.fontSans}`;
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    let hiddenOverflow = 0;
    const hiddenTag = tr("st.legendHiddenTag", null, "已隐藏");

    for (let i = 0; i < boardSeries.length; i += 1) {
      const s = boardSeries[i];
      const muted = state.chartMuted.has(s.key);
      const axisTag = s.axis === "right" ? tr("chart.axisRightShort", null, "右") : tr("chart.axisLeftShort", null, "左");
      const label = muted ? `[${axisTag}] ${s.name}（${hiddenTag}）` : `[${axisTag}] ${s.name}`;
      const textW = Math.min(220, ctx.measureText(label).width);
      const pillW = 24 + textW + 10;
      if (legendX + pillW > width - 48) {
        if (legendY + legendRowH <= maxLegendY) {
          legendY += legendRowH + 4;
          legendX = 12;
        } else {
          hiddenOverflow = boardSeries.length - i;
          break;
        }
      }
      const isFocused = !muted && state.focusedKey === s.key;

      ctx.save();
      if (muted) {
        ctx.fillStyle = tokens.dark ? "rgba(148,163,184,0.06)" : "rgba(15,23,42,0.03)";
        ctx.strokeStyle = tokens.muted;
        ctx.lineWidth = 1;
        ctx.setLineDash([3, 2]);
      } else {
        ctx.fillStyle = isFocused ? `${s.color}26` : `${s.color}12`;
        ctx.strokeStyle = isFocused ? s.color : `${s.color}66`;
        ctx.lineWidth = isFocused ? 1.5 : 1;
      }
      roundRect(ctx, legendX, legendY, pillW, legendRowH, 5);
      ctx.fill();
      ctx.stroke();
      ctx.setLineDash([]);

      // 图标：显示态用曲线专属色，隐藏态灰化虚线
      const iconColor = muted ? tokens.muted : s.color;
      ctx.strokeStyle = iconColor;
      ctx.fillStyle = iconColor;
      ctx.lineWidth = muted ? 1.5 : 2;
      if (muted) ctx.setLineDash([2, 2]);
      const cy = legendY + legendRowH / 2;
      ctx.beginPath();
      if (s.kind === "switch") {
        ctx.moveTo(legendX + 6, cy + 4);
        ctx.lineTo(legendX + 11, cy + 4);
        ctx.lineTo(legendX + 11, cy - 4);
        ctx.lineTo(legendX + 18, cy - 4);
        ctx.stroke();
      } else {
        ctx.moveTo(legendX + 6, cy);
        ctx.lineTo(legendX + 18, cy);
        ctx.stroke();
        ctx.setLineDash([]);
        ctx.beginPath();
        ctx.arc(legendX + 12, cy, 2.6, 0, Math.PI * 2);
        if (muted) ctx.stroke();
        else ctx.fill();
      }
      ctx.setLineDash([]);

      const shownText = truncateText(ctx, label, textW);
      ctx.fillStyle = muted ? tokens.muted : tokens.text;
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      ctx.fillText(shownText, legendX + 23, cy + 0.5);

      // 隐藏态在文字上绘制细删除线，强化视觉对比
      if (muted) {
        const measuredW = Math.min(textW, ctx.measureText(shownText).width);
        ctx.strokeStyle = tokens.muted;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(legendX + 23, Math.round(cy) + 0.5);
        ctx.lineTo(legendX + 23 + measuredW, Math.round(cy) + 0.5);
        ctx.stroke();
      }
      ctx.restore();

      state.legendHits.push({ key: s.key, x: legendX, y: legendY, w: pillW, h: legendRowH });
      legendX += pillW + 6;
    }

    if (hiddenOverflow > 0) {
      const moreText = `+${hiddenOverflow}`;
      const moreW = ctx.measureText(moreText).width + 14;
      const mx = Math.min(legendX, width - moreW - 10);
      ctx.fillStyle = tokens.surface;
      ctx.strokeStyle = tokens.border;
      roundRect(ctx, mx, legendY, moreW, legendRowH, 5);
      ctx.fill();
      ctx.stroke();
      ctx.fillStyle = tokens.textSecondary;
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      ctx.fillText(moreText, mx + 7, legendY + legendRowH / 2 + 0.5);
      state.legendHits.push({ key: null, overflow: true, x: mx, y: legendY, w: moreW, h: legendRowH });
    }

    if (!visibleSeries.length) {
      state.chartCache = null;
      if (emptyEl) {
        emptyEl.textContent = tr("st.chartAllMuted", null, "全部曲线已隐藏，点击顶部曲线标题恢复显示。");
        emptyEl.hidden = false;
      }
      hideTooltip();
      return;
    }

    const leftSeries = visibleSeries.filter((s) => s.axis !== "right");
    const rightSeries = visibleSeries.filter((s) => s.axis === "right");

    const padTop = legendY + legendRowH + 14;
    const padBottom = 30;
    const padLeft = leftSeries.length ? 62 : 20;
    const padRight = rightSeries.length ? 62 : 20;
    const plotW = Math.max(40, width - padLeft - padRight);
    const plotH = Math.max(40, height - padTop - padBottom);

    const { startMs, endMs } = computeTimeBounds();
    state.plotBox = { padLeft, padTop, plotW, plotH, startMs, endMs };
    const slots = alignedSamples(startMs, endMs);
    if (emptyEl) emptyEl.hidden = true;

    const leftBounds = leftSeries.length ? computeAxisBounds(leftSeries, slots, "left", startMs, endMs) : null;
    const rightBounds = rightSeries.length ? computeAxisBounds(rightSeries, slots, "right", startMs, endMs) : null;

    // 2. 绘制网格与坐标轴边框
    ctx.strokeStyle = tokens.grid;
    ctx.lineWidth = 1;

    const yTickCount = Math.max(3, Math.min(6, Math.floor(plotH / 42)));
    const refBounds = leftBounds || rightBounds;
    const refTicks = niceTicks(refBounds.min, refBounds.max, yTickCount);
    const yMap = (val, b) => padTop + plotH - ((val - b.min) / (b.max - b.min)) * plotH;
    const xMap = (ms) => padLeft + ((ms - startMs) / Math.max(1, endMs - startMs)) * plotW;

    ctx.font = `11px ${tokens.fontMono}`;
    ctx.textBaseline = "middle";

    // 水平网格线 & 左轴刻度
    if (leftBounds) {
      const lTicks = niceTicks(leftBounds.min, leftBounds.max, yTickCount);
      ctx.textAlign = "right";
      for (const tick of lTicks) {
        const y = yMap(tick, leftBounds);
        if (y < padTop - 2 || y > padTop + plotH + 2) continue;
        ctx.beginPath();
        ctx.strokeStyle = tokens.grid;
        ctx.moveTo(padLeft, Math.round(y) + 0.5);
        ctx.lineTo(padLeft + plotW, Math.round(y) + 0.5);
        ctx.stroke();

        ctx.fillStyle = tokens.muted;
        ctx.fillText(formatNumber(tick, "analog"), padLeft - 7, y);
      }
      if (leftBounds.unit) {
        ctx.fillStyle = tokens.textSecondary;
        ctx.textAlign = "left";
        ctx.fillText(leftBounds.unit, 8, padTop - 8);
      }
    } else {
      for (const tick of refTicks) {
        const y = yMap(tick, refBounds);
        if (y < padTop - 2 || y > padTop + plotH + 2) continue;
        ctx.beginPath();
        ctx.strokeStyle = tokens.grid;
        ctx.moveTo(padLeft, Math.round(y) + 0.5);
        ctx.lineTo(padLeft + plotW, Math.round(y) + 0.5);
        ctx.stroke();
      }
    }

    // 右轴刻度
    if (rightBounds) {
      const rTicks = niceTicks(rightBounds.min, rightBounds.max, yTickCount);
      ctx.textAlign = "left";
      for (const tick of rTicks) {
        const y = yMap(tick, rightBounds);
        if (y < padTop - 2 || y > padTop + plotH + 2) continue;
        ctx.fillStyle = tokens.muted;
        ctx.fillText(formatNumber(tick, "analog"), padLeft + plotW + 7, y);
      }
      if (rightBounds.unit) {
        ctx.fillStyle = tokens.textSecondary;
        ctx.textAlign = "right";
        ctx.fillText(rightBounds.unit, width - 8, padTop - 8);
      }
    }

    // 垂直时间网格线 & X 轴刻度（防重叠）
    const spanMs = Math.max(1000, endMs - startMs);
    const showDate = spanMs >= 12 * 3600 * 1000;
    const minLabelPx = showDate ? 112 : 76;
    const maxXTicks = Math.max(2, Math.floor(plotW / minLabelPx));
    const xStepMs = chooseTimeStep(spanMs, maxXTicks);
    const firstTick = Math.ceil(startMs / xStepMs) * xStepMs;

    ctx.textAlign = "center";
    ctx.textBaseline = "top";
    let lastLabelRight = -Infinity;
    for (let t = firstTick; t <= endMs; t += xStepMs) {
      const x = xMap(t);
      ctx.beginPath();
      ctx.strokeStyle = tokens.grid;
      ctx.moveTo(Math.round(x) + 0.5, padTop);
      ctx.lineTo(Math.round(x) + 0.5, padTop + plotH);
      ctx.stroke();

      const label = formatTimeShort(t, showDate);
      const labelW = ctx.measureText(label).width;
      if (x - labelW / 2 >= lastLabelRight + 6) {
        ctx.fillStyle = tokens.muted;
        ctx.fillText(label, x, padTop + plotH + 7);
        lastLabelRight = x + labelW / 2;
      }
    }

    // 绘图区外框
    ctx.strokeStyle = tokens.border;
    ctx.strokeRect(padLeft + 0.5, padTop + 0.5, plotW, plotH);

    // 3. 裁剪绘图区并逐条绘制曲线（支持各点独立采样周期、断采断线、开关量阶跃线与孤立单点圆点）
    ctx.save();
    ctx.beginPath();
    ctx.rect(padLeft, padTop, plotW, plotH);
    ctx.clip();

    const perSeriesPoints = new Map();
    for (const s of visibleSeries) {
      const bounds = s.axis === "right" ? rightBounds : leftBounds;
      if (!bounds) continue;
      const isFocused = state.focusedKey === s.key;
      const gapLimitMs = Math.max((Number(s.interval_seconds) || DEFAULT_INTERVAL_SECONDS) * 3500, 10000);
      const pts = [];
      const validPts = [];
      for (const slot of slots) {
        const rec = slot.samples?.[s.key];
        if (rec === undefined) continue; // 非本点采样时刻，保持连线
        if (!rec.ok || !Number.isFinite(rec.v)) {
          pts.push(null);
          continue;
        }
        const pt = { t: slot.time_ms, x: xMap(slot.time_ms), y: yMap(rec.v, bounds), v: rec.v, ok: true, f: true };
        pts.push(pt);
        validPts.push(pt);
      }
      perSeriesPoints.set(s.key, { validPts, gapLimitMs });

      ctx.strokeStyle = s.color;
      ctx.fillStyle = s.color;
      ctx.lineWidth = isFocused ? Math.min(6, (s.width || 2) + 1.5) : (s.width || 2);
      ctx.lineJoin = "round";
      ctx.lineCap = "round";
      if (isFocused) {
        ctx.shadowColor = s.color;
        ctx.shadowBlur = 6;
      } else {
        ctx.shadowBlur = 0;
      }

      let prev = null;
      let segmentLen = 0;
      ctx.beginPath();
      for (let i = 0; i < pts.length; i += 1) {
        const cur = pts[i];
        if (!cur) {
          if (segmentLen === 1 && prev) drawDot(ctx, prev.x, prev.y, Math.max(3, ctx.lineWidth + 1));
          ctx.stroke();
          ctx.beginPath();
          prev = null;
          segmentLen = 0;
          continue;
        }
        if (!prev || (cur.t - prev.t) > gapLimitMs) {
          if (segmentLen === 1 && prev) drawDot(ctx, prev.x, prev.y, Math.max(3, ctx.lineWidth + 1));
          ctx.stroke();
          ctx.beginPath();
          ctx.moveTo(cur.x, cur.y);
          segmentLen = 1;
        } else {
          if (s.kind === "switch") {
            ctx.lineTo(cur.x, prev.y);
            ctx.lineTo(cur.x, cur.y);
          } else {
            ctx.lineTo(cur.x, cur.y);
          }
          segmentLen += 1;
        }
        prev = cur;
      }
      ctx.stroke();
      if (segmentLen === 1 && prev) {
        drawDot(ctx, prev.x, prev.y, Math.max(3, ctx.lineWidth + 1));
      }
      ctx.shadowBlur = 0;
    }
    ctx.restore();
    renderStatsBar(visibleSeries, perSeriesPoints);

    // 缓存静态底图（不含框选与悬停游标），供 mousemove rAF 零重算复用
    const offscreen = state.chartCache?.canvas || document.createElement("canvas");
    if (offscreen.width !== pixelW || offscreen.height !== pixelH) {
      offscreen.width = pixelW;
      offscreen.height = pixelH;
    }
    const offCtx = offscreen.getContext("2d");
    offCtx.setTransform(1, 0, 0, 1, 0, 0);
    offCtx.clearRect(0, 0, pixelW, pixelH);
    offCtx.drawImage(canvas, 0, 0);
    state.chartCache = {
      canvas: offscreen,
      pixelW,
      pixelH,
      themeKey,
      tokens,
      padLeft,
      padTop,
      plotW,
      plotH,
      startMs,
      endMs,
      visibleSeries,
      perSeriesPoints
    };

    drawChartOverlay(ctx, tokens, state.chartCache);
  }

  function roundRect(ctx, x, y, w, h, r) {
    ctx.beginPath();
    ctx.moveTo(x + r, y);
    ctx.arcTo(x + w, y, x + w, y + h, r);
    ctx.arcTo(x + w, y + h, x, y + h, r);
    ctx.arcTo(x, y + h, x, y, r);
    ctx.arcTo(x, y, x + w, y, r);
    ctx.closePath();
  }

  function truncateText(ctx, text, maxW) {
    if (ctx.measureText(text).width <= maxW) return text;
    let out = text;
    while (out.length > 2 && ctx.measureText(out + "…").width > maxW) {
      out = out.slice(0, -1);
    }
    return out + "…";
  }

  function drawDot(ctx, x, y, r) {
    ctx.beginPath();
    ctx.arc(x, y, r, 0, Math.PI * 2);
    ctx.fill();
  }

  function chooseTimeStep(spanMs, maxTicks) {
    const candidates = [
      1000, 2000, 5000, 10000, 15000, 30000,
      60000, 120000, 300000, 600000, 900000, 1800000,
      3600000, 7200000, 14400000, 21600000, 43200000, 86400000
    ];
    const rough = spanMs / Math.max(2, maxTicks);
    for (const c of candidates) {
      if (c >= rough) return c;
    }
    return candidates[candidates.length - 1];
  }

  function findNearestPoint(pts, targetMs, maxDistMs) {
    if (!pts || !pts.length) return null;
    let lo = 0;
    let hi = pts.length - 1;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (pts[mid].t < targetMs) lo = mid + 1;
      else hi = mid;
    }
    let best = pts[lo];
    if (lo > 0 && Math.abs(pts[lo - 1].t - targetMs) < Math.abs(best.t - targetMs)) {
      best = pts[lo - 1];
    }
    return Math.abs(best.t - targetMs) <= Math.max(maxDistMs, 30000) ? best : null;
  }

  function showTooltip(payload, anchor) {
    const tip = el("st-chart-tooltip");
    if (!tip) return;
    tip.classList.remove("is-left");
    tip.style.right = "auto";
    // 测量前先复位坐标并按绘图区实际可用宽度设上限，防止旧 left 挤压导致长名称截断数值。
    tip.style.left = "0px";
    tip.style.top = "0px";
    if (anchor && typeof anchor === "object" && Number.isFinite(anchor.right) && Number.isFinite(anchor.left)) {
      tip.style.maxWidth = Math.max(180, Math.floor(anchor.right - anchor.left - 8)) + "px";
      tip.style.maxHeight = Math.max(48, Math.floor((anchor.bottom ?? 240) - (anchor.top ?? 0) - 8)) + "px";
    }
    if (Array.isArray(payload)) {
      tip.textContent = payload.join("\n");
    } else if (payload && typeof payload === "object") {
      const frag = document.createDocumentFragment();
      const timeEl = document.createElement("div");
      timeEl.className = "st-tip-time";
      timeEl.textContent = payload.time || "";
      frag.append(timeEl);
      for (const item of payload.items || []) {
        const rowEl = document.createElement("div");
        rowEl.className = "st-tip-row";
        const labelEl = document.createElement("span");
        labelEl.className = "st-tip-label";
        const dotEl = document.createElement("span");
        dotEl.className = "st-tip-dot";
        dotEl.style.background = item.color || "currentColor";
        const nameEl = document.createElement("span");
        nameEl.className = "st-tip-name";
        nameEl.textContent = item.name || "";
        labelEl.append(dotEl, nameEl);
        const valEl = document.createElement("span");
        valEl.className = "st-tip-val";
        valEl.textContent = item.value ?? "—";
        rowEl.append(labelEl, valEl);
        frag.append(rowEl);
      }
      tip.replaceChildren(frag);
    }
    tip.hidden = false;
    if (anchor && typeof anchor === "object" && Number.isFinite(anchor.x)) {
      const gap = 12;
      const tipW = tip.offsetWidth || 160;
      const tipH = tip.offsetHeight || 42;
      const minX = (anchor.left ?? 0) + 4;
      const maxX = Math.max(minX, (anchor.right ?? tip.parentElement?.clientWidth ?? 400) - tipW - 4);
      let tipLeft = anchor.x + gap;
      if (tipLeft + tipW > (anchor.right ?? 400) - 4) tipLeft = anchor.x - gap - tipW;
      tipLeft = Math.max(minX, Math.min(maxX, tipLeft));
      const minY = (anchor.top ?? 0) + 4;
      const maxY = Math.max(minY, (anchor.bottom ?? tip.parentElement?.clientHeight ?? 240) - tipH - 4);
      const tipTop = Math.max(minY, Math.min(maxY, Math.round((anchor.y ?? minY) - tipH / 2)));
      tip.style.left = Math.round(tipLeft) + "px";
      tip.style.top = Math.round(tipTop) + "px";
    }
  }

  function hideTooltip() {
    const tip = el("st-chart-tooltip");
    if (tip) tip.hidden = true;
  }

  /* ==================== 缩放、重置与 CSV 导出 ==================== */
  function zoomWindow(factor) {
    const { startMs, endMs } = computeTimeBounds();
    const center = (startMs + endMs) / 2;
    const half = Math.max(30000, Math.min(183 * 86400000, ((endMs - startMs) / 2) * factor));
    state.customZoomBounds = { startMs: Math.round(center - half), endMs: Math.round(center + half) };
    renderStatus();
    drawChart();
  }

  function resetView() {
    state.customZoomBounds = null;
    const next = clone(state.settings);
    next.view.range_mode = "rolling";
    next.view.tw_unit = "hour";
    next.view.tw_pan_mode = "right";
    next.view.tw_pinned_ms = null;
    next.view.window_minutes = 60;
    next.view.step_seconds = 0;
    next.view.from = "";
    next.view.until = "";
    next.view.axes.left.auto = true;
    next.view.axes.right.auto = true;
    state.focusedKey = null;
    if (stTimeWindow) stTimeWindow.setState({ unit: "hour", panMode: "right", pinnedMs: null }, { silent: true });
    void saveSettings(next, { silent: true });
  }

  async function exportPng() {
    const canvas = el("st-canvas");
    if (!canvas || !canvas.width || !canvas.height) {
      if (state.host?.notice) state.host.notice(tr("st.noDataExport", null, "暂无采样点可导出"), true);
      return;
    }
    const dbStem = (state.database || "rtdb").replace(/\.[^.]+$/, "");
    const filename = `${dbStem}_sample_trends_${Date.now()}.png`;
    if (typeof window.scadaExportFile === "function") {
      const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/png"));
      if (blob) {
        await window.scadaExportFile({ title: "导出采样曲线图片", filename, blob, mimeType: "image/png" });
        return;
      }
    }
    const a = document.createElement("a");
    a.href = canvas.toDataURL("image/png");
    a.download = filename;
    a.click();
  }

  function exportPlanJson() {
    const series = state.settings.series || [];
    if (!series.length) {
      if (state.host?.notice) state.host.notice(tr("st.noDataExport", null, "暂无采样点可导出"), true);
      return;
    }
    const payload = {
      version: 1,
      database: state.database || "",
      exported_at: new Date().toISOString(),
      series: clone(series),
      view: clone(state.settings.view || defaultSettings().view)
    };
    const text = JSON.stringify(payload, null, 2);
    const dbStem = (state.database || "rtdb").replace(/\.[^.]+$/, "");
    const filename = `${dbStem}_sample_plan.json`;
    if (typeof window.scadaExportFile === "function") {
      void window.scadaExportFile({ title: "导出采样方案 JSON", filename, content: text, mimeType: "application/json;charset=utf-8" });
      return;
    }
    const blob = new Blob([text], { type: "application/json;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  async function importPlanFile(file) {
    if (!file) return;
    const text = await file.text();
    let parsed;
    try {
      parsed = JSON.parse(text);
    } catch {
      throw new Error(tr("st.importPlanInvalid", null, "方案文件不是有效的 JSON"));
    }
    const incoming = Array.isArray(parsed) ? parsed : parsed?.series;
    if (!Array.isArray(incoming) || !incoming.length) {
      throw new Error(tr("st.importPlanEmpty", null, "方案文件中未包含有效的采样点列表"));
    }
    if (incoming.length > MAX_POINTS) {
      throw new Error(tr("st.limitReached", { max: MAX_POINTS }, `最多支持定义 ${MAX_POINTS} 个采样点`));
    }
    const title = tr("st.importPlanTitle", null, "导入采样点方案");
    const msg = tr(
      "st.importPlanConfirm",
      { count: incoming.length },
      `确定用该方案（共 ${incoming.length} 个采样点）覆盖当前数据库的采样点定义？`
    );
    const ok = state.host?.confirmAction ? await state.host.confirmAction(title, msg) : window.confirm(msg);
    if (!ok) return;
    await ensureSynced();
    const next = clone(state.settings);
    next.series = incoming;
    if (parsed?.view && typeof parsed.view === "object") next.view = parsed.view;
    state.chartMuted.clear();
    await saveSettings(next);
  }

  async function clearAllPoints() {
    const count = (state.settings.series || []).length;
    if (!count) return;
    const title = tr("st.clearAllTitle", null, "清空全部采样点");
    const msg = tr(
      "st.clearAllConfirm",
      { count },
      `确定清空当前数据库的全部 ${count} 个采样点？后台将停止采集并清除这些点的历史缓存。`
    );
    const ok = state.host?.confirmAction ? await state.host.confirmAction(title, msg) : window.confirm(msg);
    if (!ok) return;
    const next = clone(state.settings);
    next.series = [];
    state.focusedKey = null;
    state.chartMuted.clear();
    await saveSettings(next);
  }

  function toggleFullscreen(forceOff = false) {
    if (state.host?.toggleBottomFullscreen) {
      state.host.toggleBottomFullscreen(forceOff);
      return;
    }
    const root = document.documentElement;
    const next = forceOff ? false : !root.classList.contains("bottom-fullscreen");
    root.classList.toggle("bottom-fullscreen", next);
    requestAnimationFrame(drawChart);
  }

  function exportCsv() {
    const series = state.settings.series || [];
    if (!series.length) {
      if (state.host?.notice) state.host.notice(tr("st.noDataExport", null, "暂无采样点可导出"), true);
      return;
    }
    const { startMs, endMs } = computeTimeBounds();
    const slots = alignedSamples(startMs, endMs).filter((s) => s.time_ms >= startMs && s.time_ms <= endMs);
    const escapeCsv = (val) => {
      const text = val === null || val === undefined ? "" : String(val);
      return /[",\r\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
    };
    const header = ["timestamp", "time_ms", ...series.map((s) => s.unit ? `${s.name} (${s.unit})` : s.name)];
    const rows = [header.map(escapeCsv).join(",")];
    for (const slot of slots) {
      const cols = [formatFullTime(slot.time_ms), slot.time_ms];
      for (const s of series) {
        const rec = slot.samples?.[s.key];
        cols.push(rec && rec.ok && Number.isFinite(rec.v) ? rec.v : "");
      }
      rows.push(cols.map(escapeCsv).join(","));
    }
    const text = "\uFEFF" + rows.join("\r\n");
    const dbStem = (state.database || "rtdb").replace(/\.[^.]+$/, "");
    const filename = `${dbStem}_sample_trends_${Date.now()}.csv`;
    if (typeof window.scadaExportFile === "function") {
      void window.scadaExportFile({ title: "导出采样曲线 CSV", filename, content: text, mimeType: "text/csv;charset=utf-8" });
      return;
    }
    const blob = new Blob([text], { type: "text/csv;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  /* ==================== 增删改采样点（含模态确认与弹窗） ==================== */
  function pickNextColor(seriesList) {
    const used = new Set(seriesList.map((s) => s.color));
    for (const color of DEFAULT_PALETTE) {
      if (!used.has(color)) return color;
    }
    return DEFAULT_PALETTE[seriesList.length % DEFAULT_PALETTE.length];
  }

  async function ensureSynced() {
    if (!state.database) throw new Error(tr("st.noDatabase", null, "请先选择数据库"));
    if (state.revision) return;
    await syncFromServer({ configOnly: !isAnyVisible(), incremental: false });
  }

  async function addOrUpdateFromCell({
    table, key, field, name, unit = "", kind = "analog", displayMode = "hidden",
    interval_seconds = DEFAULT_INTERVAL_SECONDS, retention_points = DEFAULT_RETENTION_POINTS
  }) {
    await ensureSynced();
    const pkey = pointKey(table, key, field);
    const next = clone(state.settings);
    const existing = next.series.find((s) => s.key === pkey);
    if (existing) {
      applyDisplayState(existing, displayMode);
      if (interval_seconds) existing.interval_seconds = Math.max(1, Math.min(3600, Math.round(interval_seconds)));
      if (retention_points) existing.retention_points = Math.max(10, Math.min(100000, Math.round(retention_points)));
      await saveSettings(next);
      return existing;
    }
    if (next.series.length >= MAX_POINTS) {
      throw new Error(tr("st.limitReached", { max: MAX_POINTS }, `最多支持定义 ${MAX_POINTS} 个采样点`));
    }
    const item = {
      key: pkey,
      point: { table, key, field },
      name: name || `${table}[${key.join(",")}].${field}`,
      unit: unit || "",
      kind: kind === "switch" ? "switch" : "analog",
      visible: displayMode !== "hidden",
      axis: displayMode === "right" ? "right" : "left",
      color: pickNextColor(next.series),
      width: 2,
      interval_seconds: Math.max(1, Math.min(3600, Math.round(interval_seconds || DEFAULT_INTERVAL_SECONDS))),
      retention_points: Math.max(10, Math.min(100000, Math.round(retention_points || DEFAULT_RETENTION_POINTS)))
    };
    next.series.push(item);
    await saveSettings(next);
    return item;
  }

  async function addSamplePoints(items) {
    await ensureSynced();
    if (!Array.isArray(items) || !items.length) return [];
    const next = clone(state.settings);
    let added = 0;
    for (const raw of items) {
      const pkey = pointKey(raw.table, raw.key, raw.field);
      if (next.series.some((s) => s.key === pkey)) continue;
      if (next.series.length >= MAX_POINTS) {
        if (added === 0) {
          throw new Error(tr("st.limitReached", { max: MAX_POINTS }, `最多支持定义 ${MAX_POINTS} 个采样点`));
        }
        break;
      }
      next.series.push({
        key: pkey,
        point: { table: raw.table, key: raw.key, field: raw.field },
        name: raw.name || `${raw.table}[${raw.key.join(",")}].${raw.field}`,
        unit: raw.unit || "",
        kind: raw.kind === "switch" ? "switch" : "analog",
        visible: false, // 采样与曲线板显示解耦：新设采样点默认隐藏，由左轴显示/右轴显示控制上板
        axis: "left",
        color: pickNextColor(next.series),
        width: 2,
        interval_seconds: DEFAULT_INTERVAL_SECONDS,
        retention_points: DEFAULT_RETENTION_POINTS
      });
      added += 1;
    }
    if (!added) return next.series;
    await saveSettings(next, { silent: true });
    if (state.host?.notice) {
      state.host.notice(tr("st.pointsAddedNotice", { count: added }, `已新增 ${added} 个采样点`));
    }
    return next.series;
  }

  async function setDisplayStateForKeys(keys, mode) {
    await ensureSynced();
    const targetKeys = new Set(keys || []);
    if (!targetKeys.size) return;
    const next = clone(state.settings);
    let changed = 0;
    for (const item of next.series) {
      if (!targetKeys.has(item.key)) continue;
      applyDisplayState(item, mode);
      if (mode !== "hidden") state.chartMuted.delete(item.key);
      changed += 1;
    }
    if (!changed) return;
    await saveSettings(next, { silent: true });
    if (state.host?.notice) {
      const label = mode === "left"
        ? tr("st.stateLeft", null, "左轴显示")
        : mode === "right"
          ? tr("st.stateRight", null, "右轴显示")
          : tr("st.stateHidden", null, "隐藏");
      state.host.notice(tr("st.displayChangedNotice", { count: changed, state: label }, `已将 ${changed} 个采样点设为「${label}」`));
    }
  }

  async function toggleAxisForCell(table, key, field) {
    const pkey = pointKey(table, key, field);
    const next = clone(state.settings);
    const existing = next.series.find((s) => s.key === pkey);
    if (!existing) return;
    existing.axis = existing.axis === "right" ? "left" : "right";
    await saveSettings(next);
  }

  async function confirmAndRemoveSeries(pkey) {
    const item = state.seriesMap.get(pkey);
    if (!item) return;
    const title = tr("st.removeConfirmTitle", null, "移除采样点");
    const msg = tr("st.removeConfirmMsg", { name: item.name }, `确定移除采样点「${item.name}」？移除后后台将停止对该点采集。`);
    const ok = state.host?.confirmAction
      ? await state.host.confirmAction(title, msg)
      : window.confirm(msg);
    if (!ok) return;
    const next = clone(state.settings);
    next.series = next.series.filter((s) => s.key !== pkey);
    if (state.focusedKey === pkey) state.focusedKey = null;
    await saveSettings(next);
  }

  async function addManyFromCells(items, axis = "left") {
    await ensureSynced();
    if (!Array.isArray(items) || !items.length) return [];
    const next = clone(state.settings);
    const targetAxis = axis === "right" ? "right" : "left";
    let added = 0;
    let updated = 0;
    for (const raw of items) {
      const pkey = pointKey(raw.table, raw.key, raw.field);
      const existing = next.series.find((s) => s.key === pkey);
      if (existing) {
        existing.axis = targetAxis;
        existing.visible = true;
        updated += 1;
        continue;
      }
      if (next.series.length >= MAX_POINTS) {
        if (added === 0 && updated === 0) {
          throw new Error(tr("st.limitReached", { max: MAX_POINTS }, `最多支持定义 ${MAX_POINTS} 个采样点`));
        }
        break;
      }
      next.series.push({
        key: pkey,
        point: { table: raw.table, key: raw.key, field: raw.field },
        name: raw.name || `${raw.table}[${raw.key.join(",")}].${raw.field}`,
        unit: raw.unit || "",
        kind: raw.kind === "switch" ? "switch" : "analog",
        visible: true,
        axis: targetAxis,
        color: pickNextColor(next.series),
        width: 2,
        interval_seconds: DEFAULT_INTERVAL_SECONDS,
        retention_points: DEFAULT_RETENTION_POINTS
      });
      added += 1;
    }
    await saveSettings(next, { silent: true });
    if (state.host?.notice) {
      state.host.notice(tr(
        "st.batchAddedNotice",
        { added, updated, total: added + updated },
        `已设置 ${added + updated} 个采样点（新增 ${added}，更新 ${updated}）`
      ));
    }
    return next.series;
  }

  async function removeManyFromCells(keys) {
    const targetKeys = new Set((keys || []).filter((k) => state.seriesMap.has(k)));
    if (!targetKeys.size) return;
    if (targetKeys.size === 1) {
      await confirmAndRemoveSeries([...targetKeys][0]);
      return;
    }
    const title = tr("st.removeConfirmTitle", null, "移除采样点");
    const msg = tr(
      "st.removeManyConfirmMsg",
      { count: targetKeys.size },
      `确定移除选中的 ${targetKeys.size} 个采样点？移除后后台将停止对这些点采集。`
    );
    const ok = state.host?.confirmAction
      ? await state.host.confirmAction(title, msg)
      : window.confirm(msg);
    if (!ok) return;
    const next = clone(state.settings);
    next.series = next.series.filter((s) => !targetKeys.has(s.key));
    if (state.focusedKey && targetKeys.has(state.focusedKey)) state.focusedKey = null;
    await saveSettings(next);
  }

  async function removeFromCell(table, key, field) {
    await confirmAndRemoveSeries(pointKey(table, key, field));
  }

  function focusPoint(table, key, field) {
    const pkey = pointKey(table, key, field);
    state.focusedKey = pkey;
    if (state.host?.openSampleChart) state.host.openSampleChart();
    renderPointList();
    requestAnimationFrame(drawChart);
  }

  /* ==================== 「＋ 添加采样点」模态对话框（全下拉选择） ==================== */
  async function openAddDialog() {
    const dlg = el("st-add-dialog");
    const tableSel = el("st-add-table");
    const rowSel = el("st-add-row");
    const fieldSel = el("st-add-field");
    const displaySel = el("st-add-display");
    const nameInput = el("st-add-name");
    const unitInput = el("st-add-unit");
    const errEl = el("st-add-error");
    if (!dlg || !tableSel || !rowSel || !fieldSel) return;

    errEl.textContent = "";
    unitInput.value = "";
    if (displaySel) displaySel.value = "hidden";
    if (el("st-add-interval")) el("st-add-interval").value = String(DEFAULT_INTERVAL_SECONDS);
    if (el("st-add-retention-preset")) el("st-add-retention-preset").value = String(DEFAULT_RETENTION_POINTS);
    if (el("st-add-retention-custom")) {
      el("st-add-retention-custom").value = String(DEFAULT_RETENTION_POINTS);
      el("st-add-retention-custom").hidden = true;
    }
    const tables = (state.host?.getTables ? state.host.getTables() : []) || [];
    state.addDialog.tables = tables;
    tableSel.textContent = "";
    if (!tables.length) {
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = tr("st.noTables", null, "当前数据库暂无表");
      tableSel.appendChild(opt);
      rowSel.textContent = "";
      fieldSel.textContent = "";
      el("st-add-confirm").disabled = true;
      dlg.showModal();
      return;
    }

    for (const t of tables) {
      const opt = document.createElement("option");
      opt.value = t.name;
      opt.textContent = t.label && t.label !== t.name ? `${t.label} (${t.name})` : t.name;
      tableSel.appendChild(opt);
    }
    const activeTable = state.host?.getCurrentTable ? state.host.getCurrentTable() : "";
    if (activeTable && tables.some((t) => t.name === activeTable)) {
      tableSel.value = activeTable;
    }
    dlg.showModal();
    await loadAddDialogTable(tableSel.value);
  }

  async function loadAddDialogTable(tableName) {
    const rowSel = el("st-add-row");
    const fieldSel = el("st-add-field");
    const errEl = el("st-add-error");
    const confirmBtn = el("st-add-confirm");
    if (!tableName || !state.host) return;
    errEl.textContent = "";
    rowSel.innerHTML = `<option value="">${tr("st.loading", null, "加载中…")}</option>`;
    fieldSel.innerHTML = `<option value="">${tr("st.loading", null, "加载中…")}</option>`;
    confirmBtn.disabled = true;

    try {
      const [schemaResp, rowsResp] = await Promise.all([
        state.host.fetchTableSchema(tableName),
        state.host.fetchTableRows(tableName, 200)
      ]);
      const def = schemaResp.definition || schemaResp;
      const columns = def.columns || [];
      const pkCols = columns.filter((c) => c.primary_key);
      const sampleCols = columns.filter((c) => isSampleableType(c.data_type, c.disp_type));
      const records = rowsResp.records || [];

      state.addDialog.schema = def;
      state.addDialog.rows = records;

      rowSel.textContent = "";
      if (!records.length) {
        const opt = document.createElement("option");
        opt.value = "";
        opt.textContent = tr("st.noRows", null, "该表暂无数据行");
        rowSel.appendChild(opt);
      } else {
        const nameCol = columns.find((c) => !c.primary_key && /name|desc|label|title/i.test(c.eng_name));
        records.forEach((rec, idx) => {
          const opt = document.createElement("option");
          opt.value = String(idx);
          const pkText = (rec.ref?.key || pkCols.map((c) => rec.row?.[c.eng_name])).join(", ");
          const desc = nameCol && rec.row?.[nameCol.eng_name] ? ` · ${rec.row[nameCol.eng_name]}` : "";
          opt.textContent = `[${pkText}]${desc}`;
          rowSel.appendChild(opt);
        });
      }

      fieldSel.textContent = "";
      if (!sampleCols.length) {
        const opt = document.createElement("option");
        opt.value = "";
        opt.textContent = tr("st.noNumericFields", null, "该表无数值或布尔字段");
        fieldSel.appendChild(opt);
      } else {
        for (const col of sampleCols) {
          const opt = document.createElement("option");
          opt.value = col.eng_name;
          const label = col.chn_name && col.chn_name !== col.eng_name ? `${col.chn_name} (${col.eng_name})` : col.eng_name;
          opt.textContent = `${label} · ${col.data_type}`;
          fieldSel.appendChild(opt);
        }
      }

      confirmBtn.disabled = !(records.length && sampleCols.length);
      updateAddDialogDefaultName();
    } catch (error) {
      errEl.textContent = error.message || String(error);
      confirmBtn.disabled = true;
    }
  }

  function updateAddDialogDefaultName() {
    const tableSel = el("st-add-table");
    const rowSel = el("st-add-row");
    const fieldSel = el("st-add-field");
    const nameInput = el("st-add-name");
    if (!tableSel || !rowSel || !fieldSel || !nameInput) return;
    const rec = state.addDialog.rows[Number(rowSel.value)];
    const def = state.addDialog.schema;
    if (!rec || !def || !fieldSel.value) return;
    const tableLabel = def.head?.chn_name || def.head?.eng_name || tableSel.value;
    const col = (def.columns || []).find((c) => c.eng_name === fieldSel.value);
    const colLabel = col?.chn_name || fieldSel.value;
    const keyText = (rec.ref?.key || []).join(",");
    nameInput.value = `${tableLabel} #${keyText} · ${colLabel}`;
  }

  /* ==================== 纵轴设置弹窗 & 曲线设置弹窗 ==================== */
  function openAxesDialog() {
    const dlg = el("st-axes-dialog");
    if (!dlg) return;
    const axes = state.settings.view?.axes || defaultSettings().view.axes;
    for (const side of ["left", "right"]) {
      const cfg = axes[side] || { auto: true, min: null, max: null, unit: "" };
      const autoEl = el(`st-axis-${side}-auto`);
      const minEl = el(`st-axis-${side}-min`);
      const maxEl = el(`st-axis-${side}-max`);
      const unitEl = el(`st-axis-${side}-unit`);
      if (autoEl) autoEl.checked = cfg.auto !== false;
      if (minEl) { minEl.value = cfg.min ?? ""; minEl.disabled = cfg.auto !== false; }
      if (maxEl) { maxEl.value = cfg.max ?? ""; maxEl.disabled = cfg.auto !== false; }
      if (unitEl) unitEl.value = cfg.unit || "";
    }
    el("st-axes-error").textContent = "";
    dlg.showModal();
  }

  function openSeriesDialog() {
    const dlg = el("st-series-dialog");
    const body = el("st-series-dialog-body");
    if (!dlg || !body) return;
    body.textContent = "";
    const series = state.settings.series || [];
    if (!series.length) {
      const p = document.createElement("p");
      p.className = "muted";
      p.textContent = tr("st.emptyListShort", null, "当前没有已定义的采样点。");
      body.appendChild(p);
    } else {
      for (const item of series) {
        const row = document.createElement("div");
        row.className = "st-series-edit-row";
        row.dataset.seriesKey = item.key;

        const color = document.createElement("input");
        color.type = "color";
        color.className = "st-ed-color";
        color.value = item.color || DEFAULT_PALETTE[0];

        const name = document.createElement("input");
        name.type = "text";
        name.className = "st-ed-name";
        name.value = item.name;
        name.maxLength = 120;
        name.placeholder = tr("st.colName", null, "名称");

        const unit = document.createElement("input");
        unit.type = "text";
        unit.className = "st-ed-unit";
        unit.value = item.unit || "";
        unit.maxLength = 24;
        unit.placeholder = tr("st.colUnit", null, "单位");

        const displaySel = document.createElement("select");
        displaySel.className = "st-ed-display";
        displaySel.innerHTML =
          `<option value="hidden">${tr("st.stateHidden", null, "隐藏")}</option>` +
          `<option value="left">${tr("st.stateLeft", null, "左轴显示")}</option>` +
          `<option value="right">${tr("st.stateRight", null, "右轴显示")}</option>`;
        displaySel.value = getDisplayState(item);

        const width = document.createElement("select");
        width.className = "st-ed-width";
        for (let w = 1; w <= 5; w += 1) {
          const opt = document.createElement("option");
          opt.value = String(w);
          opt.textContent = `${w}px`;
          width.appendChild(opt);
        }
        width.value = String(item.width || 2);

        const intervalInput = document.createElement("input");
        intervalInput.type = "number";
        intervalInput.className = "st-ed-interval";
        intervalInput.min = "1";
        intervalInput.max = "3600";
        intervalInput.step = "1";
        intervalInput.value = String(item.interval_seconds || DEFAULT_INTERVAL_SECONDS);
        intervalInput.title = tr("st.colInterval", null, "采样周期(秒)");

        const retInput = document.createElement("input");
        retInput.type = "number";
        retInput.className = "st-ed-retention";
        retInput.min = "10";
        retInput.max = "100000";
        retInput.step = "10";
        retInput.value = String(item.retention_points || DEFAULT_RETENTION_POINTS);
        retInput.title = tr("st.colRetentionPts", null, "后台留存(点数)");

        row.append(color, name, unit, displaySel, width, intervalInput, retInput);
        body.appendChild(row);
      }
    }
    el("st-series-error").textContent = "";
    dlg.showModal();
  }

  /* ==================== 曲线区右键菜单 ==================== */
  function closeChartMenu() {
    const menu = el("st-chart-context-menu");
    if (menu) menu.hidden = true;
    state.contextSeriesKey = null;
  }

  function openChartMenu(event, hitKey) {
    event.preventDefault();
    event.stopPropagation();
    const menu = el("st-chart-context-menu");
    if (!menu) return;
    state.contextSeriesKey = hitKey || null;
    const item = hitKey ? state.seriesMap.get(hitKey) : null;
    const seriesSection = el("st-cm-series-group");
    if (seriesSection) seriesSection.hidden = !item;
    if (item) {
      const btnAxis = menu.querySelector('[data-st-action="switch-axis"]');
      const btnVis = menu.querySelector('[data-st-action="toggle-visible"]');
      if (btnAxis) {
        btnAxis.textContent = item.axis === "right"
          ? tr("st.cmToLeft", null, "切换至左轴")
          : tr("st.cmToRight", null, "切换至右轴");
      }
      if (btnVis) {
        const isMuted = state.chartMuted.has(item.key);
        btnVis.textContent = isMuted
          ? tr("st.cmShow", null, "显示此曲线")
          : tr("st.cmHide", null, "隐藏此曲线");
      }
    }
    menu.hidden = false;
    const margin = 8;
    const left = Math.max(margin, Math.min(event.clientX, window.innerWidth - menu.offsetWidth - margin));
    const top = Math.max(margin, Math.min(event.clientY, window.innerHeight - menu.offsetHeight - margin));
    menu.style.left = `${left}px`;
    menu.style.top = `${top}px`;
  }

  function hitTestLegend(canvas, clientX, clientY) {
    const rect = canvas.getBoundingClientRect();
    const x = clientX - rect.left;
    const y = clientY - rect.top;
    for (const box of state.legendHits) {
      if (x >= box.x && x <= box.x + box.w && y >= box.y && y <= box.y + box.h) {
        return box;
      }
    }
    return null;
  }

  /* ==================== 事件绑定 ==================== */
  function bindEvents() {
    // 添加采样点弹窗：留存点数预设切换
    el("st-add-retention-preset")?.addEventListener("change", (e) => {
      const custom = el("st-add-retention-custom");
      if (!custom) return;
      if (e.target.value === "custom") {
        custom.hidden = false;
        custom.focus();
      } else {
        custom.hidden = true;
        custom.value = e.target.value;
      }
    });

    // 添加采样点弹窗
    el("st-add-btn")?.addEventListener("click", () => void openAddDialog());
    el("st-add-table")?.addEventListener("change", (e) => void loadAddDialogTable(e.target.value));
    el("st-add-row")?.addEventListener("change", updateAddDialogDefaultName);
    el("st-add-field")?.addEventListener("change", updateAddDialogDefaultName);
    el("st-add-cancel")?.addEventListener("click", () => el("st-add-dialog")?.close());
    el("st-add-close-x")?.addEventListener("click", () => el("st-add-dialog")?.close());
    el("st-add-confirm")?.addEventListener("click", async () => {
      const table = el("st-add-table")?.value;
      const rowIdx = Number(el("st-add-row")?.value);
      const field = el("st-add-field")?.value;
      const displayMode = el("st-add-display")?.value || "hidden";
      const intervalSec = Number(el("st-add-interval")?.value || DEFAULT_INTERVAL_SECONDS);
      const retPreset = el("st-add-retention-preset")?.value;
      const retentionPts = retPreset === "custom"
        ? Number(el("st-add-retention-custom")?.value || DEFAULT_RETENTION_POINTS)
        : Number(retPreset || DEFAULT_RETENTION_POINTS);
      const name = (el("st-add-name")?.value || "").trim();
      const unit = (el("st-add-unit")?.value || "").trim();
      const errEl = el("st-add-error");
      const rec = state.addDialog.rows[rowIdx];
      const def = state.addDialog.schema;
      if (!table || !rec || !field || !def) {
        errEl.textContent = tr("st.selectComplete", null, "请选择完整的表、行和字段");
        return;
      }
      if (!Number.isFinite(retentionPts) || retentionPts < 10 || retentionPts > 100000) {
        errEl.textContent = tr("st.retentionRangeErr", null, "后台留存点数须在 10–100000 之间");
        return;
      }
      const col = (def.columns || []).find((c) => c.eng_name === field);
      const key = rec.ref?.key || (def.columns || []).filter((c) => c.primary_key).map((c) => rec.row?.[c.eng_name]);
      try {
        await addOrUpdateFromCell({
          table,
          key,
          field,
          name,
          unit,
          kind: isBoolType(col?.data_type, col?.disp_type) ? "switch" : "analog",
          displayMode,
          interval_seconds: Math.max(1, Math.min(3600, Math.round(intervalSec))),
          retention_points: Math.round(retentionPts)
        });
        el("st-add-dialog")?.close();
      } catch (error) {
        errEl.textContent = error.message || String(error);
      }
    });

    // 曲线板工具栏：统一时间窗口胶囊 + 对齐步长
    ensureStTimeWindow();
    el("st-step-seconds")?.addEventListener("change", (e) => {
      const next = clone(state.settings);
      next.view.step_seconds = Number(e.target.value) || 0;
      void saveSettings(next, { silent: true });
    });

    el("st-zoom-in")?.addEventListener("click", () => zoomWindow(0.5));
    el("st-zoom-out")?.addEventListener("click", () => zoomWindow(2.0));
    el("st-zoom-reset")?.addEventListener("click", resetView);
    el("st-axes-btn")?.addEventListener("click", openAxesDialog);
    el("st-series-btn")?.addEventListener("click", openSeriesDialog);
    el("st-export-png")?.addEventListener("click", exportPng);
    el("st-export-csv")?.addEventListener("click", exportCsv);
    el("st-toggle-fullscreen")?.addEventListener("click", () => toggleFullscreen());

    el("st-batch-left")?.addEventListener("click", () => {
      const keys = (state.settings.series || []).map((s) => s.key);
      if (keys.length) void setDisplayStateForKeys(keys, "left");
    });
    el("st-batch-hide")?.addEventListener("click", () => {
      const keys = (state.settings.series || []).map((s) => s.key);
      if (keys.length) void setDisplayStateForKeys(keys, "hidden");
    });
    el("st-export-plan")?.addEventListener("click", exportPlanJson);
    el("st-import-plan")?.addEventListener("click", () => el("st-import-plan-file")?.click());
    el("st-import-plan-file")?.addEventListener("change", async (e) => {
      const file = e.target.files?.[0];
      e.target.value = "";
      if (!file) return;
      try {
        await importPlanFile(file);
      } catch (error) {
        if (state.host?.notice) state.host.notice(error.message || String(error), true);
      }
    });
    el("st-clear-all")?.addEventListener("click", () => void clearAllPoints());

    // 纵轴设置弹窗
    for (const side of ["left", "right"]) {
      el(`st-axis-${side}-auto`)?.addEventListener("change", (e) => {
        const auto = e.target.checked;
        if (el(`st-axis-${side}-min`)) el(`st-axis-${side}-min`).disabled = auto;
        if (el(`st-axis-${side}-max`)) el(`st-axis-${side}-max`).disabled = auto;
      });
    }
    el("st-axes-cancel")?.addEventListener("click", () => el("st-axes-dialog")?.close());
    el("st-axes-close-x")?.addEventListener("click", () => el("st-axes-dialog")?.close());
    el("st-axes-apply")?.addEventListener("click", async () => {
      const errEl = el("st-axes-error");
      const next = clone(state.settings);
      for (const side of ["left", "right"]) {
        const auto = Boolean(el(`st-axis-${side}-auto`)?.checked);
        const minRaw = el(`st-axis-${side}-min`)?.value;
        const maxRaw = el(`st-axis-${side}-max`)?.value;
        const unit = (el(`st-axis-${side}-unit`)?.value || "").trim();
        const minVal = minRaw === "" ? null : Number(minRaw);
        const maxVal = maxRaw === "" ? null : Number(maxRaw);
        if (!auto && minVal !== null && maxVal !== null && minVal >= maxVal) {
          errEl.textContent = tr("st.axisRangeErr", null, "纵轴最小值必须小于最大值");
          return;
        }
        next.view.axes[side] = { auto, min: minVal, max: maxVal, unit };
      }
      try {
        await saveSettings(next);
        el("st-axes-dialog")?.close();
      } catch (error) {
        errEl.textContent = error.message || String(error);
      }
    });

    // 曲线设置弹窗
    el("st-series-cancel")?.addEventListener("click", () => el("st-series-dialog")?.close());
    el("st-series-close-x")?.addEventListener("click", () => el("st-series-dialog")?.close());
    el("st-series-apply")?.addEventListener("click", async () => {
      const errEl = el("st-series-error");
      const next = clone(state.settings);
      const rows = el("st-series-dialog-body")?.querySelectorAll(".st-series-edit-row") || [];
      for (const row of rows) {
        const key = row.dataset.seriesKey;
        const item = next.series.find((s) => s.key === key);
        if (!item) continue;
        item.color = row.querySelector(".st-ed-color")?.value || item.color;
        const nameVal = (row.querySelector(".st-ed-name")?.value || "").trim();
        if (nameVal) item.name = nameVal;
        item.unit = (row.querySelector(".st-ed-unit")?.value || "").trim();
        applyDisplayState(item, row.querySelector(".st-ed-display")?.value || "hidden");
        item.width = Number(row.querySelector(".st-ed-width")?.value || 2);
        const iv = Number(row.querySelector(".st-ed-interval")?.value || DEFAULT_INTERVAL_SECONDS);
        const rp = Number(row.querySelector(".st-ed-retention")?.value || DEFAULT_RETENTION_POINTS);
        if (!Number.isFinite(iv) || iv < 1 || iv > 3600) {
          errEl.textContent = tr("st.colInterval", null, "采样周期(秒)") + " (1–3600)";
          return;
        }
        if (!Number.isFinite(rp) || rp < 10 || rp > 100000) {
          errEl.textContent = tr("st.retentionRangeErr", null, "后台留存点数须在 10–100000 之间");
          return;
        }
        item.interval_seconds = Math.round(iv);
        item.retention_points = Math.round(rp);
      }
      try {
        await saveSettings(next);
        el("st-series-dialog")?.close();
      } catch (error) {
        errEl.textContent = error.message || String(error);
      }
    });

    // Canvas 交互：悬停十字准星、拖拽框选时间区间放大、点击图例显隐、滚轮缩放、右键菜单
    const canvas = el("st-canvas");
    if (canvas) {
      let suppressClickOnce = false;
      canvas.addEventListener("mousedown", (event) => {
        if (event.button !== 0 || !state.plotBox) return;
        const hit = hitTestLegend(canvas, event.clientX, event.clientY);
        if (hit) return;
        const rect = canvas.getBoundingClientRect();
        const x = event.clientX - rect.left;
        const y = event.clientY - rect.top;
        const b = state.plotBox;
        if (x >= b.padLeft && x <= b.padLeft + b.plotW && y >= b.padTop && y <= b.padTop + b.plotH) {
          state.brush = { startX: x, curX: x };
        }
      });
      canvas.addEventListener("mousemove", (event) => {
        const rect = canvas.getBoundingClientRect();
        const x = event.clientX - rect.left;
        const y = event.clientY - rect.top;
        if (state.brush) {
          state.brush.curX = x;
          state.hover = null;
          scheduleHoverDraw();
          return;
        }
        const hit = hitTestLegend(canvas, event.clientX, event.clientY);
        canvas.style.cursor = hit ? "pointer" : "crosshair";
        state.hover = hit ? null : { x, y };
        scheduleHoverDraw();
      });
      const finishBrush = () => {
        const brush = state.brush;
        const b = state.plotBox;
        state.brush = null;
        if (!brush || !b) return;
        const delta = Math.abs(brush.curX - brush.startX);
        if (delta >= 12 && b.plotW > 0) {
          suppressClickOnce = true;
          const x1 = Math.max(b.padLeft, Math.min(b.padLeft + b.plotW, Math.min(brush.startX, brush.curX)));
          const x2 = Math.max(b.padLeft, Math.min(b.padLeft + b.plotW, Math.max(brush.startX, brush.curX)));
          const fromMs = Math.round(b.startMs + ((x1 - b.padLeft) / b.plotW) * (b.endMs - b.startMs));
          const untilMs = Math.round(b.startMs + ((x2 - b.padLeft) / b.plotW) * (b.endMs - b.startMs));
          if (untilMs - fromMs >= 1000) {
            const next = clone(state.settings);
            next.view.range_mode = "fixed";
            next.view.from = formatDateTimeInput(fromMs);
            next.view.until = formatDateTimeInput(untilMs);
            void saveSettings(next, { silent: true });
            return;
          }
        }
        scheduleHoverDraw();
      };
      canvas.addEventListener("mouseup", finishBrush);
      canvas.addEventListener("mouseleave", () => {
        if (state.brush) finishBrush();
        state.hover = null;
        scheduleHoverDraw();
      });
      canvas.addEventListener("click", (event) => {
        if (suppressClickOnce) { suppressClickOnce = false; return; }
        const hit = hitTestLegend(canvas, event.clientX, event.clientY);
        if (!hit) return;
        if (hit.overflow) {
          openSeriesDialog();
          return;
        }
        if (state.chartMuted.has(hit.key)) state.chartMuted.delete(hit.key);
        else state.chartMuted.add(hit.key);
        drawChart();
      });
      canvas.addEventListener("wheel", (event) => {
        if (!(state.settings.series || []).length) return;
        event.preventDefault();
        zoomWindow(event.deltaY < 0 ? 0.75 : 1.35);
      }, { passive: false });
      canvas.addEventListener("contextmenu", (event) => {
        const hit = hitTestLegend(canvas, event.clientX, event.clientY);
        openChartMenu(event, hit && !hit.overflow ? hit.key : null);
      });
    }

    // 曲线区右键菜单点击
    el("st-chart-context-menu")?.addEventListener("click", (event) => {
      const btn = event.target.closest("button[data-st-action]");
      if (!btn) return;
      const action = btn.dataset.stAction;
      const hitKey = state.contextSeriesKey;
      closeChartMenu();
      if (action === "switch-axis" && hitKey) {
        const next = clone(state.settings);
        const item = next.series.find((s) => s.key === hitKey);
        if (item) {
          item.axis = item.axis === "right" ? "left" : "right";
          void saveSettings(next, { silent: true });
        }
      } else if (action === "toggle-visible" && hitKey) {
        if (state.chartMuted.has(hitKey)) state.chartMuted.delete(hitKey);
        else state.chartMuted.add(hitKey);
        drawChart();
      } else if (action === "remove-series" && hitKey) {
        void confirmAndRemoveSeries(hitKey);
      } else if (action === "axes-settings") {
        openAxesDialog();
      } else if (action === "series-settings") {
        openSeriesDialog();
      } else if (action === "zoom-in") {
        zoomWindow(0.5);
      } else if (action === "zoom-out") {
        zoomWindow(2.0);
      } else if (action === "zoom-reset") {
        resetView();
      } else if (action === "export-png") {
        exportPng();
      } else if (action === "export-csv") {
        exportCsv();
      }
    });

    document.addEventListener("click", (e) => {
      if (!e.target.closest("#st-chart-context-menu")) closeChartMenu();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        closeChartMenu();
        if (document.documentElement.classList.contains("bottom-fullscreen") && !document.querySelector("dialog[open]")) {
          toggleFullscreen(true);
        }
      }
    });
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) stopPolling();
      else if (isAnyVisible() && state.database) void syncFromServer({ incremental: true });
    });

    const wrap = el("st-chart-wrap");
    if (wrap && typeof ResizeObserver === "function") {
      new ResizeObserver(() => {
        if (state.chartVisible) requestAnimationFrame(drawChart);
      }).observe(wrap);
    }
  }

  function handleVisibilityChange(becameVisible) {
    if (becameVisible) {
      if (state.database) {
        void syncFromServer({ configOnly: false, incremental: state.historyLoaded });
      } else {
        renderAll();
      }
      if (state.chartVisible) requestAnimationFrame(drawChart);
    } else if (!isAnyVisible()) {
      stopPolling();
    }
    if (!state.chartVisible) closeChartMenu();
  }

  /* ==================== 对外公开接口 ==================== */
  return {
    isSampleableType,
    isBoolType,
    pointKey,
    init(hostApi) {
      state.host = hostApi;
      if (state.initialized) return;
      state.initialized = true;
      bindEvents();
      renderAll();
    },
    setContext(workspace, database) {
      const ws = workspace || "";
      const db = database || "";
      if (ws === state.workspace && db === state.database) return;
      stopPolling();
      clearTimeout(state.wheelTimer);
      state.wheelTimer = null;
      if (state.hoverRaf !== null) {
        cancelAnimationFrame(state.hoverRaf);
        state.hoverRaf = null;
      }
      state.syncAbort?.abort();
      state.syncAbort = null;
      state.syncSeq += 1;
      state.loading = false;
      state.chartCache = null;
      state.workspace = ws;
      state.database = db;
      state.historyLoaded = false;
      state.revision = null;
      state.samples = [];
      state.pointCounts = {};
      state.chartMuted.clear();
      state.lastNotifiedSeriesSig = "";
      state.lastSampleMs = 0;
      state.focusedKey = null;
      state.hover = null;
      state.brush = null;
      state.error = "";
      state.settings = defaultSettings();
      rebuildSeriesMap();
      notifyHostSeriesChanged();
      renderAll();
      if (db) {
        void syncFromServer({ configOnly: !isAnyVisible(), incremental: false });
      }
    },
    setListVisible(visible) {
      const next = Boolean(visible);
      if (next === state.listVisible) return;
      state.listVisible = next;
      handleVisibilityChange(next);
    },
    setChartVisible(visible) {
      const next = Boolean(visible);
      if (next === state.chartVisible) return;
      state.chartVisible = next;
      handleVisibilityChange(next);
    },
    setActive(active) {
      this.setListVisible(active);
    },
    isSamplePoint(table, key, field) {
      if (!table || !field || !key) return null;
      return state.seriesMap.get(pointKey(table, key, field)) || null;
    },
    addOrUpdateFromCell,
    addSamplePoints,
    addManyFromCells,
    setDisplayStateForKeys,
    toggleAxisForCell,
    removeFromCell,
    removeManyFromCells,
    focusPoint,
    refresh() {
      if (!state.database) return;
      void syncFromServer({ configOnly: !isAnyVisible(), incremental: state.historyLoaded });
    },
    redraw() {
      renderAll();
    },
    getSeriesCount() {
      return (state.settings.series || []).length;
    }
  };
})();
