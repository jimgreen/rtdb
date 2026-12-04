/* RTDB 实用化 AI 助手工作台弹窗（基于 DeepSeek + Agent Harness）
 * 功能：
 * 1. 浮动工程窗口：标题栏拖拽、多方向调节大小、最大化/还原、位置尺寸持久化；
 * 2. 主题 100% 跟随主画面 14 套 data-theme（含结果页内嵌 HTML 预览 iframe 实时换肤）与三语 i18n；
 * 3. 左侧历史指令栏：IndexedDB 本地持久化、关键词高亮、时间/状态筛选、右键菜单、安全二次确认删除；
 * 4. 独立「结果」直览页与宽屏「分屏」视图：支持上一份/下一份切换、SQL 一键填入/执行、HTML 渲染/原文切换、打印与下载；
 * 5. 等候指令队列：支持多条排队、拖拽/上下调序、撤回编辑、删除指令以及运行中「插入当前 (Steer)」实时修正；
 * 6. 多人并发隔离：每浏览器自动分配独立 X-AI-Client-Id，模型/权限/步数/温度偏好独立本地存储，互不冲突。
 */
(function () {
  const WIN_STORAGE_KEY = "rtdb.ai.window.v2";
  const PREFS_STORAGE_KEY = "rtdb.ai.prefs.v2";
  const CLIENT_ID_KEY = "rtdb.ai.clientId.v1";
  const SB_OPEN_KEY = "rtdb.ai.sb.open.v1";
  const SB_WIDTH_KEY = "rtdb.ai.sb.width.v1";
  const SPLIT_W_KEY = "rtdb.ai.split.w.v1";
  const IDB_NAME = "rtdb_ai_assistant_db";
  const IDB_VERSION = 1;

  const ICONS = {
    spark: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3l1.9 5.3L19 10l-5.1 1.7L12 17l-1.9-5.3L5 10l5.1-1.7L12 3z"/><path d="M19 15l.8 2.2L22 18l-2.2.8L19 21l-.8-2.2L16 18l2.2-.8L19 15z"/></svg>',
    sidebar: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="4" width="18" height="16" rx="2"/><line x1="9" y1="4" x2="9" y2="20"/></svg>',
    plus: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg>',
    settings: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9c.26.6.85 1 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg>',
    max: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><rect x="4" y="4" width="16" height="16" rx="2"/></svg>',
    close: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>',
    send: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><line x1="22" y1="2" x2="11" y2="13"/><polygon points="22 2 15 22 11 13 2 9 22 2"/></svg>',
    stop: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><rect x="6" y="6" width="12" height="12" rx="2"/></svg>',
    play: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><polygon points="6 4 20 12 6 20 6 4"/></svg>',
    copy: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>',
    arrowIn: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><polyline points="9 10 4 15 9 20"/><path d="M20 4v7a4 4 0 0 1-4 4H4"/></svg>',
    inject: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><polyline points="15 10 20 15 15 20"/><path d="M4 4v7a4 4 0 0 0 4 4h12"/></svg>',
    edit: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 20h9"/><path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z"/></svg>',
    trash: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/></svg>',
    up: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><polyline points="18 15 12 9 6 15"/></svg>',
    down: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><polyline points="6 9 12 15 18 9"/></svg>',
    prev: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><polyline points="15 18 9 12 15 6"/></svg>',
    next: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><polyline points="9 18 15 12 9 6"/></svg>',
    print: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><polyline points="6 9 6 2 18 2 18 9"/><path d="M6 18H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2"/><rect x="6" y="14" width="12" height="8"/></svg>',
    download: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>',
    external: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>',
    shield: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>',
    retry: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><polyline points="23 4 23 10 17 10"/><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/></svg>',
    checkCircle: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><polyline points="8.5 12.5 11 15 15.8 9.5"/></svg>',
    xCircle: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/></svg>',
  };

  function tr(key, fallback, params) {
    const i18n = window.rtdbI18n;
    if (i18n && typeof i18n.t === "function") {
      const val = i18n.t(key, params);
      if (val && val !== key) return val;
    }
    let text = fallback || key;
    if (params) {
      for (const [k, v] of Object.entries(params)) {
        text = text.replaceAll(`{${k}}`, String(v));
      }
    }
    return text;
  }

  function escapeHtml(text) {
    return String(text ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function getClientId() {
    let cid = "";
    try { cid = (localStorage.getItem(CLIENT_ID_KEY) || "").trim(); } catch {}
    if (!cid) {
      const bytes = new Uint8Array(6);
      if (window.crypto?.getRandomValues) window.crypto.getRandomValues(bytes);
      else for (let i = 0; i < 6; i++) bytes[i] = Math.floor(Math.random() * 256);
      cid = "ai-" + Array.from(bytes).map((b) => b.toString(16).padStart(2, "0")).join("");
      try { localStorage.setItem(CLIENT_ID_KEY, cid); } catch {}
    }
    return cid;
  }

  function loadLocalPrefs() {
    try {
      const raw = JSON.parse(localStorage.getItem(PREFS_STORAGE_KEY) || "null");
      if (raw && typeof raw === "object") return raw;
    } catch {}
    return {};
  }

  function saveLocalPrefs(patch) {
    const next = { ...loadLocalPrefs(), ...patch };
    try { localStorage.setItem(PREFS_STORAGE_KEY, JSON.stringify(next)); } catch {}
    return next;
  }

  function formatClock(tsMs) {
    const d = new Date(tsMs || Date.now());
    const pad = (n) => String(n).padStart(2, "0");
    return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  }

  function formatShortDate(tsMs) {
    const d = new Date(tsMs || Date.now());
    const pad = (n) => String(n).padStart(2, "0");
    return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  function stripMdBrief(raw) {
    return String(raw || "")
      .replace(/```[\s\S]*?```/g, " ")
      .replace(/[#>*_`~|\-]+/g, " ")
      .replace(/\s+/g, " ")
      .trim();
  }

  function highlightKwHtml(text, kw) {
    const raw = String(text || "");
    if (!kw) return escapeHtml(raw);
    const escKw = kw.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    try {
      const re = new RegExp(`(${escKw})`, "gi");
      return raw.split(re).map((part, idx) => (
        idx % 2 === 1 ? `<mark class="ai-sb-hl">${escapeHtml(part)}</mark>` : escapeHtml(part)
      )).join("");
    } catch {
      return escapeHtml(raw);
    }
  }

  function extractEmbeddedHtml(rawText) {
    const src = String(rawText || "").replace(/\r\n?/g, "\n");
    if (!src.includes("```")) return null;
    const re = /```(?:html|htm)?\s*\n([\s\S]*?)```/gi;
    let m;
    while ((m = re.exec(src)) !== null) {
      const body = (m[1] || "").trim();
      if (/(?:<!doctype\s+html|<html[\s>])/i.test(body) && /<\/html>/i.test(body)) {
        const titleMatch = body.match(/<title[^>]*>([\s\S]*?)<\/title>/i);
        const title = (titleMatch && titleMatch[1] ? titleMatch[1].trim() : "") || "HTML Report";
        return {
          html: body,
          title,
          filename: "rtdb_ai_report.html",
          textWithoutHtml: (src.slice(0, m.index) + "\n" + src.slice(m.index + m[0].length)).replace(/\n{3,}/g, "\n\n").trim(),
        };
      }
    }
    return null;
  }

  function buildHostThemePayload() {
    const rootEl = document.documentElement;
    const theme = rootEl.getAttribute("data-theme") || "minimalist-light";
    const cs = getComputedStyle(rootEl);
    const g = (v, fb = "") => (cs.getPropertyValue(v) || "").trim() || fb;
    const scheme = g("color-scheme", "light");
    const isLight = scheme.includes("light") && !scheme.includes("dark");
    const bgCanvas = g("--bg-canvas", isLight ? "#F8FAFC" : "#0B0F19");
    const bgSurface = g("--bg-surface", isLight ? "#FFFFFF" : "#111827");
    const bgSubtle = g("--bg-subtle", isLight ? "#F1F5F9" : "#1E293B");
    const textPrimary = g("--text-primary", isLight ? "#0F172A" : "#F8FAFC");
    const textSecondary = g("--text-secondary", isLight ? "#475569" : "#94A3B8");
    const accent = g("--accent", "#2563EB");
    const border = g("--border", isLight ? "#E2E8F0" : "rgba(255,255,255,0.10)");
    const fontSans = g("--font-sans", "system-ui, sans-serif");
    const fontMono = g("--font-mono", "ui-monospace, monospace");
    const cssText = `
      :root, html, html[data-theme] {
        color-scheme: ${isLight ? "light" : "dark"} !important;
        --bg-canvas: ${bgCanvas} !important;
        --bg-surface: ${bgSurface} !important;
        --bg-subtle: ${bgSubtle} !important;
        --text-primary: ${textPrimary} !important;
        --text-secondary: ${textSecondary} !important;
        --accent: ${accent} !important;
        --border: ${border} !important;
        --font-sans: ${fontSans} !important;
        --font-mono: ${fontMono} !important;
      }
      html, body { background: ${bgCanvas} !important; color: ${textPrimary} !important; font-family: ${fontSans} !important; }
    `;
    return { type: "ql-theme-sync", theme, isLight, cssText };
  }

  function injectThemeIntoHtml(rawHtml) {
    const payload = buildHostThemePayload();
    const styleTag = `<style id="__rtdb_ai_host_theme__">${payload.cssText}</style>`;
    const bridgeScript =
      `<script>(function(){window.addEventListener("message",function(e){var d=e.data;if(!d||d.type!=="ql-theme-sync")return;` +
      `document.documentElement.setAttribute("data-theme",d.theme);` +
      `var st=document.getElementById("__rtdb_ai_host_theme__");if(st)st.textContent=d.cssText;});})();<` + `/script>`;
    let out = String(rawHtml || "");
    if (/<\/head>/i.test(out)) return out.replace(/<\/head>/i, `${styleTag}\n${bridgeScript}\n</head>`);
    return `${styleTag}\n${bridgeScript}\n${out}`;
  }

  function formatInlineMarkdown(raw) {
    let s = escapeHtml(raw);
    const codes = [];
    s = s.replace(/`([^`\n]+)`/g, (_, c) => {
      codes.push(`<code class="ai-inline-code">${c}</code>`);
      return `\u0000C${codes.length - 1}\u0000`;
    });
    s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    s = s.replace(/\*([^*\n]+)\*/g, "<em>$1</em>");
    return s.replace(/\u0000C(\d+)\u0000/g, (_, idx) => codes[Number(idx)] || "");
  }

  function renderMarkdown(source, blocksOut) {
    const text = String(source || "").replace(/\r\n?/g, "\n");
    if (!text.trim()) return "";
    const parts = [];
    const fenceRe = /```([a-zA-Z0-9_-]*)\n([\s\S]*?)```/g;
    let lastIndex = 0;
    let match;
    while ((match = fenceRe.exec(text)) !== null) {
      if (match.index > lastIndex) parts.push({ type: "text", content: text.slice(lastIndex, match.index) });
      parts.push({ type: "code", lang: (match[1] || "").toLowerCase(), content: match[2].replace(/\n$/, "") });
      lastIndex = fenceRe.lastIndex;
    }
    if (lastIndex < text.length) parts.push({ type: "text", content: text.slice(lastIndex) });

    const htmlChunks = [];
    for (const part of parts) {
      if (part.type === "code") {
        const idx = blocksOut.length;
        const isSql = part.lang === "sql" || (!part.lang && /^\s*(SELECT|WITH|INSERT|UPDATE|DELETE|EXPLAIN)\b/i.test(part.content));
        blocksOut.push({ code: part.content, isSql });
        const langLabel = part.lang ? part.lang.toUpperCase() : (isSql ? "SQL" : "CODE");
        const sqlActions = isSql
          ? `<button type="button" class="ghost ai-code-btn" data-ai-sql-fill="${idx}">${ICONS.arrowIn}<span>${escapeHtml(tr("ai.fillSql", "填入 SQL 栏"))}</span></button>`
            + `<button type="button" class="ai-code-btn ai-code-run" data-ai-sql-run="${idx}">${ICONS.play}<span>${escapeHtml(tr("ai.runSql", "立即执行"))}</span></button>`
          : "";
        htmlChunks.push(
          `<div class="ai-code-block">`
          + `<div class="ai-code-head"><span class="ai-code-lang">${escapeHtml(langLabel)}</span>`
          + `<div class="ai-code-actions">${sqlActions}<button type="button" class="ghost ai-code-btn" data-ai-code-copy="${idx}">${ICONS.copy}<span>${escapeHtml(tr("ai.copy", "复制"))}</span></button></div>`
          + `</div><pre><code>${escapeHtml(part.content)}</code></pre></div>`
        );
        continue;
      }

      const lines = part.content.split("\n");
      let i = 0;
      while (i < lines.length) {
        const line = lines[i];
        const trimmed = line.trim();
        if (!trimmed) { i += 1; continue; }
        if (/^([-*_]){3,}$/.test(trimmed)) { htmlChunks.push('<hr class="ai-md-hr">'); i += 1; continue; }
        if (trimmed.includes("|") && i + 1 < lines.length && /^\s*\|?[\s:-]+\|[\s|:-]*$/.test(lines[i + 1])) {
          const splitRow = (row) => row.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
          const headers = splitRow(line);
          i += 2;
          const rows = [];
          while (i < lines.length && lines[i].trim() && lines[i].includes("|")) {
            rows.push(splitRow(lines[i]));
            i += 1;
          }
          const ths = headers.map((h) => `<th>${formatInlineMarkdown(h)}</th>`).join("");
          const trs = rows.map((r) => `<tr>${headers.map((_, ci) => `<td>${formatInlineMarkdown(r[ci] ?? "")}</td>`).join("")}</tr>`).join("");
          htmlChunks.push(`<div class="ai-md-table-wrap"><table class="ai-md-table"><thead><tr>${ths}</tr></thead><tbody>${trs}</tbody></table></div>`);
          continue;
        }
        const hMatch = trimmed.match(/^(#{1,4})\s+(.+)$/);
        if (hMatch) {
          const level = Math.min(4, hMatch[1].length + 2);
          htmlChunks.push(`<h${level} class="ai-md-h">${formatInlineMarkdown(hMatch[2])}</h${level}>`);
          i += 1;
          continue;
        }
        if (trimmed.startsWith(">")) {
          const qLines = [];
          while (i < lines.length && lines[i].trim().startsWith(">")) {
            qLines.push(formatInlineMarkdown(lines[i].trim().replace(/^>\s?/, "")));
            i += 1;
          }
          htmlChunks.push(`<blockquote class="ai-md-quote">${qLines.join("<br>")}</blockquote>`);
          continue;
        }
        if (/^\s*[-*•]\s+/.test(line)) {
          const items = [];
          while (i < lines.length && /^\s*[-*•]\s+/.test(lines[i])) {
            items.push(`<li>${formatInlineMarkdown(lines[i].replace(/^\s*[-*•]\s+/, ""))}</li>`);
            i += 1;
          }
          htmlChunks.push(`<ul class="ai-md-list">${items.join("")}</ul>`);
          continue;
        }
        if (/^\s*\d+[.)]\s+/.test(line)) {
          const items = [];
          while (i < lines.length && /^\s*\d+[.)]\s+/.test(lines[i])) {
            items.push(`<li>${formatInlineMarkdown(lines[i].replace(/^\s*\d+[.)]\s+/, ""))}</li>`);
            i += 1;
          }
          htmlChunks.push(`<ol class="ai-md-list">${items.join("")}</ol>`);
          continue;
        }
        const para = [];
        while (
          i < lines.length
          && lines[i].trim()
          && !/^([-*_]){3,}$/.test(lines[i].trim())
          && !/^(#{1,4})\s+/.test(lines[i].trim())
          && !lines[i].trim().startsWith(">")
          && !/^\s*[-*•]\s+/.test(lines[i])
          && !/^\s*\d+[.)]\s+/.test(lines[i])
          && !(lines[i].includes("|") && i + 1 < lines.length && /^\s*\|?[\s:-]+\|[\s|:-]*$/.test(lines[i + 1]))
        ) {
          para.push(formatInlineMarkdown(lines[i]));
          i += 1;
        }
        htmlChunks.push(`<p class="ai-md-p">${para.join("<br>")}</p>`);
      }
    }
    return htmlChunks.join("");
  }

  /* ==================== IndexedDB 历史指令持久化 ==================== */
  const aiDb = {
    db: null,
    async init() {
      if (!window.indexedDB) return null;
      return new Promise((resolve) => {
        const req = indexedDB.open(IDB_NAME, IDB_VERSION);
        req.onupgradeneeded = (e) => {
          const db = e.target.result;
          if (!db.objectStoreNames.contains("items")) {
            db.createObjectStore("items", { keyPath: "id" });
          }
        };
        req.onsuccess = () => { this.db = req.result; resolve(this.db); };
        req.onerror = () => resolve(null);
      });
    },
    async putItem(item) {
      if (!this.db || !item || !item.id) return;
      return new Promise((resolve) => {
        try {
          const tx = this.db.transaction("items", "readwrite");
          tx.objectStore("items").put(item);
          tx.oncomplete = () => resolve();
          tx.onerror = () => resolve();
        } catch { resolve(); }
      });
    },
    async deleteItem(id) {
      if (!this.db || !id) return;
      return new Promise((resolve) => {
        try {
          const tx = this.db.transaction("items", "readwrite");
          tx.objectStore("items").delete(id);
          tx.oncomplete = () => resolve();
          tx.onerror = () => resolve();
        } catch { resolve(); }
      });
    },
    async getAllItems() {
      if (!this.db) return [];
      return new Promise((resolve) => {
        try {
          const tx = this.db.transaction("items", "readonly");
          const req = tx.objectStore("items").getAll();
          req.onsuccess = () => resolve((req.result || []).sort((a, b) => (a.createdAt || 0) - (b.createdAt || 0)));
          req.onerror = () => resolve([]);
        } catch { resolve([]); }
      });
    },
    async clearAll() {
      if (!this.db) return;
      return new Promise((resolve) => {
        try {
          const tx = this.db.transaction("items", "readwrite");
          tx.objectStore("items").clear();
          tx.oncomplete = () => resolve();
          tx.onerror = () => resolve();
        } catch { resolve(); }
      });
    },
  };

  async function copyText(str, noticeFn) {
    const text = String(str || "");
    if (!text) return false;
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text);
        noticeFn?.(tr("ai.copiedCode", "已复制"), "ok");
        return true;
      }
    } catch {}
    try {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      ta.remove();
      noticeFn?.(tr("ai.copiedCode", "已复制"), "ok");
      return true;
    } catch { return false; }
  }

  function downloadTextFile(content, filename, mime = "text/markdown;charset=utf-8") {
    const blob = new Blob([content], { type: mime });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
  }

  const controller = {
    clientId: getClientId(),
    bridge: null,
    root: null,
    panel: null,
    open: false,
    maximized: false,
    configOpen: false,
    config: null,
    sessionId: null,
    activeRunId: null,
    activeItemId: null,
    abortController: null,
    running: false,
    contextTimer: null,
    themeObserver: null,

    // 视图与布局状态
    activeTab: "log", // "log" | "result" | "split"
    sidebarOpen: true,
    sidebarWidth: 236,
    splitLogPct: 44,

    // 历史记录、当前结果与排队序列
    items: [], // [{ id, runId, prompt, steers:[{text,status,ts}], status, model, permissionMode, logs:[{time,text}], reasoning, tools:[...], answer, errorText, context, usage, durationMs, collapsed, createdAt }]
    selectedItemId: null,
    resultShowSource: false,
    queuedCommands: [], // [{ id, text, model, permissionMode, createdAt }]
    queueCollapsed: false,

    // 代码块存储与输入历史翻找
    codeStore: new Map(), // scopeKey -> [{code, isSql}]
    inputHistIndex: -1,
    inputHistDraft: "",
    inputHistSnap: [],
    ctxMenuItemId: null,
    confirmCallback: null,

    async init(bridge) {
      this.bridge = bridge || {};
      this.root = document.getElementById("ai-assistant-root");
      if (!this.root) return;

      const savedSbOpen = localStorage.getItem(SB_OPEN_KEY);
      this.sidebarOpen = savedSbOpen !== "0";
      const savedSbW = parseInt(localStorage.getItem(SB_WIDTH_KEY) || "", 10);
      if (Number.isFinite(savedSbW) && savedSbW >= 180 && savedSbW <= 380) this.sidebarWidth = savedSbW;
      const savedSplit = parseFloat(localStorage.getItem(SPLIT_W_KEY) || "");
      if (Number.isFinite(savedSplit) && savedSplit >= 25 && savedSplit <= 72) this.splitLogPct = savedSplit;

      this._buildDom();
      this._restoreBounds();
      this._applyLayoutVars();
      this._bindTopbarButton();
      this._bindDragAndResize();
      this._watchHostTheme();
      await aiDb.init();
      const stored = await aiDb.getAllItems();
      // 刷新页面后，遗留的 working 条目标记为已中止避免卡死排队
      let patched = false;
      this.items = stored.map((it) => {
        if (it.status === "working") {
          patched = true;
          return { ...it, status: "cancelled", collapsed: true, errorText: it.errorText || tr("ai.aborted", "已中止") };
        }
        return it;
      });
      if (patched) {
        for (const it of this.items) await aiDb.putItem(it);
      }

      this._renderHistorySidebar(true);
      this._renderLogFeed(true);
      const lastDone = this.items.slice().reverse().find((it) => it.status === "done");
      if (lastDone) {
        this.selectedItemId = lastDone.id;
        this._renderResultPane(lastDone);
        this._renderHistorySidebar(true);
      }
      this._refreshConfig();

      if (window.rtdbI18n && typeof window.rtdbI18n.onChange === "function") {
        window.rtdbI18n.onChange(() => this._syncLabels());
      }
    },

    async _apiJson(url, method = "GET", body = null) {
      const headers = { "X-AI-Client-Id": this.clientId };
      const opts = { method, headers };
      if (body !== null) {
        headers["Content-Type"] = "application/json";
        opts.body = JSON.stringify(body);
      }
      const res = await fetch(url, opts);
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        const err = new Error(data.error || `HTTP ${res.status}`);
        err.status = res.status;
        throw err;
      }
      return data;
    },

    _watchHostTheme() {
      if (this.themeObserver) this.themeObserver.disconnect();
      this.themeObserver = new MutationObserver(() => {
        this._syncResultIframeTheme();
      });
      this.themeObserver.observe(document.documentElement, {
        attributes: true,
        attributeFilter: ["data-theme"],
      });
    },

    _syncResultIframeTheme() {
      const iframe = this.panel?.querySelector("#ai-result-viewport iframe.ai-result-iframe");
      if (!iframe || !iframe.contentWindow) return;
      try { iframe.contentWindow.postMessage(buildHostThemePayload(), "*"); } catch {}
    },

    _bindTopbarButton() {
      const btn = document.getElementById("open-ai-assistant");
      if (btn) btn.addEventListener("click", () => this.toggle());
    },

    toggle(force) {
      const next = typeof force === "boolean" ? force : !this.open;
      if (next) this.show();
      else this.hide();
    },

    show() {
      if (!this.panel) return;
      this.open = true;
      this.panel.hidden = false;
      document.getElementById("open-ai-assistant")?.setAttribute("aria-pressed", "true");
      this._syncContextBar();
      this._refreshConfig();
      this._updateSplitAvailability();
      requestAnimationFrame(() => {
        this._syncSidebarIndicator(true);
        this.panel.querySelector("#ai-prompt-input")?.focus();
      });
      if (!this.contextTimer) {
        this.contextTimer = setInterval(() => {
          if (this.open) this._syncContextBar();
        }, 1500);
      }
    },

    hide() {
      if (!this.panel) return;
      this.open = false;
      this.panel.hidden = true;
      this._closeContextMenu();
      document.getElementById("open-ai-assistant")?.setAttribute("aria-pressed", "false");
    },

    _buildDom() {
      this.root.innerHTML = `
        <section id="ai-assistant-dialog" class="ai-window" role="dialog" aria-label="AI 助手" hidden>
          <!-- 多边拖拽缩放热区 -->
          <div class="ai-edge-resize ai-edge-n" data-edge="n" aria-hidden="true"></div>
          <div class="ai-edge-resize ai-edge-s" data-edge="s" aria-hidden="true"></div>
          <div class="ai-edge-resize ai-edge-e" data-edge="e" aria-hidden="true"></div>
          <div class="ai-edge-resize ai-edge-w" data-edge="w" aria-hidden="true"></div>
          <div class="ai-resize-handle" id="ai-resize-handle" data-edge="se" aria-hidden="true"></div>

          <!-- 1. 顶部标题与控制条 -->
          <header class="ai-win-head" id="ai-win-drag-handle">
            <div class="ai-win-title-group">
              <button type="button" id="ai-toggle-sidebar" class="ghost ai-head-btn" title="显示 / 隐藏历史指令栏" aria-label="历史指令栏" data-i18n-title="ai.toggleSidebar">${ICONS.sidebar}</button>
              <span class="ai-win-brand">${ICONS.spark}<strong data-i18n="ai.title">AI 助手</strong></span>
              <span id="ai-status-dot" class="ai-status-dot" title="就绪"></span>
              <select id="ai-model-select" class="ai-head-select" aria-label="DeepSeek 模型" title="DeepSeek 模型">
                <option value="deepseek-chat">deepseek-chat (V3)</option>
                <option value="deepseek-reasoner">deepseek-reasoner (R1)</option>
              </select>
              <select id="ai-perm-select" class="ai-head-select" aria-label="Harness 权限模式" title="Harness 权限模式">
                <option value="readonly" data-i18n="ai.permReadonly">只读巡检</option>
                <option value="supervised" selected data-i18n="ai.permSupervised">读写受控</option>
                <option value="auto_write" data-i18n="ai.permAutoWrite">自动普通写</option>
              </select>
            </div>
            <div class="ai-win-actions">
              <button type="button" id="ai-new-session" class="ghost ai-head-btn" title="新对话上下文" aria-label="新对话上下文" data-i18n-title="ai.newSession">${ICONS.plus}</button>
              <button type="button" id="ai-toggle-config" class="ghost ai-head-btn" title="DeepSeek 与 Harness 配置" aria-label="配置" data-i18n-title="ai.configTitle">${ICONS.settings}</button>
              <button type="button" id="ai-toggle-max" class="ghost ai-head-btn" title="最大化 / 还原" aria-label="最大化" data-i18n-title="ai.maximize">${ICONS.max}</button>
              <button type="button" id="ai-close-btn" class="ghost ai-head-btn" title="关闭 (Esc)" aria-label="关闭" data-i18n-title="ai.close">${ICONS.close}</button>
            </div>
          </header>

          <!-- 2. 上下文胶囊与配置状态条 -->
          <div class="ai-context-strip">
            <span id="ai-context-pill" class="ai-context-pill">—</span>
            <div class="ai-context-right">
              <span id="ai-client-pill" class="ai-client-pill" title="独立客户端 ID"></span>
              <button type="button" id="ai-key-status-btn" class="ai-key-badge" title="点击配置 DeepSeek API Key">—</button>
            </div>
          </div>

          <!-- 3. 内联配置抽屉 -->
          <div id="ai-config-drawer" class="ai-config-drawer" hidden>
            <div class="ai-cfg-grid">
              <label class="ai-cfg-field ai-cfg-span2">
                <span data-i18n="ai.cfgApiKey">DeepSeek API Key</span>
                <div class="ai-cfg-key-row">
                  <input id="ai-cfg-apikey" type="password" autocomplete="off" placeholder="sk-...">
                  <button type="button" id="ai-cfg-clear-key" class="ghost small" data-i18n="ai.cfgClearKey">清除</button>
                </div>
              </label>
              <label class="ai-cfg-field ai-cfg-span2">
                <span data-i18n="ai.cfgBaseUrl">API Base URL</span>
                <input id="ai-cfg-baseurl" type="url" value="https://api.deepseek.com" placeholder="https://api.deepseek.com">
              </label>
              <label class="ai-cfg-field">
                <span data-i18n="ai.cfgMaxSteps">最大步数</span>
                <select id="ai-cfg-maxsteps">
                  <option value="4">4</option>
                  <option value="6">6</option>
                  <option value="8" selected>8</option>
                  <option value="12">12</option>
                  <option value="16">16</option>
                  <option value="20">20</option>
                </select>
              </label>
              <label class="ai-cfg-field">
                <span data-i18n="ai.cfgTemp">温度系数</span>
                <select id="ai-cfg-temp">
                  <option value="0">0.0</option>
                  <option value="0.2" selected>0.2</option>
                  <option value="0.5">0.5</option>
                  <option value="0.7">0.7</option>
                  <option value="1">1.0</option>
                </select>
              </label>
            </div>
            <div class="ai-cfg-footer">
              <span id="ai-cfg-feedback" class="ai-cfg-feedback"></span>
              <div class="button-row">
                <button type="button" id="ai-cfg-test" class="secondary small" data-i18n="ai.cfgTest">测试连通</button>
                <button type="button" id="ai-cfg-save" class="small" data-i18n="ai.cfgSave">保存配置</button>
              </div>
            </div>
          </div>

          <!-- 4. 主体区域：左侧历史指令栏 + 右侧工作台 -->
          <div class="ai-body-shell" id="ai-body-shell">
            <aside class="ai-hist-sidebar" id="ai-hist-sidebar" aria-label="历史指令">
              <div class="ai-sb-head">
                <div class="ai-sb-title-wrap">
                  <span class="ai-sb-title" data-i18n="ai.histTitle">历史指令</span>
                  <span class="ai-sb-count" id="ai-sb-count">0</span>
                </div>
                <div class="ai-sb-actions">
                  <button type="button" id="ai-sb-clear-all" class="ghost ai-icon-mini" title="清空全部历史" data-i18n-title="ai.clearAllHist">${ICONS.trash}</button>
                  <button type="button" id="ai-sb-close" class="ghost ai-icon-mini" title="隐藏历史栏" data-i18n-title="ai.hideSidebar">${ICONS.close}</button>
                </div>
              </div>
              <div class="ai-sb-search-bar">
                <div class="ai-sb-search-row">
                  <input id="ai-sb-search" class="ai-sb-input" type="search" placeholder="关键词筛选…" data-i18n-placeholder="ai.histSearch">
                  <button type="button" id="ai-sb-reset" class="ghost ai-icon-mini" hidden title="重置筛选" data-i18n-title="ai.resetFilter">${ICONS.close}</button>
                </div>
                <div class="ai-sb-filter-row">
                  <select id="ai-sb-time" class="ai-sb-select" aria-label="按时间过滤">
                    <option value="all" data-i18n="ai.timeAll">全部时间</option>
                    <option value="today" data-i18n="ai.timeToday">今天</option>
                    <option value="24h" data-i18n="ai.time24h">近24h</option>
                    <option value="7d" data-i18n="ai.time7d">近7天</option>
                    <option value="30d" data-i18n="ai.time30d">近30天</option>
                  </select>
                  <select id="ai-sb-status" class="ai-sb-select" aria-label="按状态过滤">
                    <option value="all" data-i18n="ai.statusAll">全部状态</option>
                    <option value="done" data-i18n="ai.statusDone">已完成</option>
                    <option value="working" data-i18n="ai.statusWorking">处理中</option>
                    <option value="error" data-i18n="ai.statusError">失败</option>
                    <option value="cancelled" data-i18n="ai.statusCancelled">已中止</option>
                  </select>
                </div>
              </div>
              <div class="ai-sb-list" id="ai-sb-list" role="listbox">
                <div class="ai-sb-indicator" id="ai-sb-indicator"></div>
              </div>
              <div class="ai-sb-resizer" id="ai-sb-resizer" title="拖拽调整宽度，双击复位"></div>
            </aside>

            <div class="ai-main-stage">
              <!-- 单行分页栏：日志 / 结果 / 分屏 + 右侧结果直览工具 -->
              <div class="ai-stage-tabbar">
                <div class="ai-tab-group" role="tablist">
                  <button type="button" id="ai-tab-log" class="ai-tab-btn is-active" role="tab" aria-selected="true">
                    <span data-i18n="ai.tabLog">日志</span>
                    <span id="ai-badge-log" class="ai-tab-pill" hidden></span>
                  </button>
                  <button type="button" id="ai-tab-result" class="ai-tab-btn" role="tab" aria-selected="false">
                    <span data-i18n="ai.tabResult">结果</span>
                    <span id="ai-badge-result" class="ai-tab-pill is-ok" hidden></span>
                  </button>
                  <button type="button" id="ai-tab-split" class="ai-tab-btn ai-tab-split" role="tab" aria-selected="false" title="左右分屏 (Alt+S)">
                    <span data-i18n="ai.tabSplit">分屏</span>
                  </button>
                </div>
                <div class="ai-result-tools" id="ai-result-tools" hidden>
                  <button type="button" id="ai-res-prev" class="ghost ai-icon-mini" title="上一份 (Alt+←)" disabled>${ICONS.prev}</button>
                  <button type="button" id="ai-res-next" class="ghost ai-icon-mini" title="下一份 (Alt+→)" disabled>${ICONS.next}</button>
                  <span id="ai-res-title" class="ai-res-title">—</span>
                  <button type="button" id="ai-res-mode" class="secondary small ai-mini-btn" hidden>原文</button>
                  <button type="button" id="ai-res-copy" class="ghost ai-icon-mini" title="复制全文" data-i18n-title="ai.copy">${ICONS.copy}</button>
                  <button type="button" id="ai-res-print" class="ghost ai-icon-mini" title="打印 / 另存 PDF" data-i18n-title="ai.printResult">${ICONS.print}</button>
                  <button type="button" id="ai-res-open" class="ghost ai-icon-mini" title="新窗口打开" hidden>${ICONS.external}</button>
                  <button type="button" id="ai-res-download" class="secondary small ai-mini-btn" title="下载结果">${ICONS.download}<span data-i18n="ai.download">下载</span></button>
                </div>
              </div>

              <!-- 日志页 + 分屏拖拽条 + 独立结果直览页 -->
              <div class="ai-stage-body" id="ai-stage-body">
                <div id="ai-pane-log" class="ai-stage-pane is-active">
                  <div id="ai-messages" class="ai-messages" aria-live="polite"></div>
                  <button type="button" id="ai-scroll-bottom" class="ai-scroll-bottom" hidden title="回到底部">${ICONS.down}</button>
                </div>
                <div class="ai-split-resizer" id="ai-split-resizer" title="拖拽调整比例，双击复位"></div>
                <div id="ai-pane-result" class="ai-stage-pane">
                  <div id="ai-result-viewport" class="ai-result-viewport">
                    <div class="ai-result-empty">—</div>
                  </div>
                </div>
              </div>

              <!-- 底部固定：等候指令序列托盘 + 快捷场景芯片 + 输入框 -->
              <footer class="ai-composer">
                <div id="ai-queue-panel" class="ai-queue-panel" hidden>
                  <div class="ai-queue-head" id="ai-queue-head">
                    <div class="ai-queue-head-left">
                      <span class="ai-queue-title" data-i18n="ai.queueTitle">等候序列</span>
                      <span id="ai-queue-count" class="ai-queue-count">0</span>
                    </div>
                    <span class="ai-queue-caret">${ICONS.down}</span>
                  </div>
                  <div id="ai-queue-list" class="ai-queue-list"></div>
                </div>

                <div class="ai-quick-bar" id="ai-quick-bar"></div>

                <div class="ai-input-wrap">
                  <textarea id="ai-prompt-input" rows="2" placeholder="输入问题或操作指令（Enter 发送/排队 · Shift+Enter 换行 · ↑↓ 翻历史）" data-i18n-placeholder="ai.inputPlaceholder"></textarea>
                  <div class="ai-composer-bar">
                    <span id="ai-run-metrics" class="ai-run-metrics">Harness · 25 Tools</span>
                    <div class="button-row">
                      <button type="button" id="ai-stop-btn" class="danger-outline small" hidden>${ICONS.stop}<span data-i18n="ai.stop">中止</span></button>
                      <button type="button" id="ai-send-btn" class="small">${ICONS.send}<span id="ai-send-label" data-i18n="ai.send">发送</span></button>
                    </div>
                  </div>
                </div>
              </footer>
            </div>
          </div>

          <!-- 历史侧栏右键菜单 -->
          <div id="ai-ctx-menu" class="ai-ctx-menu" role="menu" hidden>
            <button type="button" id="ai-ctx-reuse" class="ai-ctx-item" role="menuitem">${ICONS.edit}<span data-i18n="ai.ctxReuse">填入编辑重发</span></button>
            <button type="button" id="ai-ctx-del-one" class="ai-ctx-item is-danger" role="menuitem">${ICONS.trash}<span data-i18n="ai.ctxDelOne">删除该条历史</span></button>
            <button type="button" id="ai-ctx-del-filtered" class="ai-ctx-item is-danger" role="menuitem" hidden>${ICONS.trash}<span id="ai-ctx-del-filtered-txt">删除当前筛选</span></button>
            <div class="ai-ctx-sep"></div>
            <button type="button" id="ai-ctx-clear-all" class="ai-ctx-item is-danger" role="menuitem">${ICONS.trash}<span data-i18n="ai.ctxClearAll">清空全部历史</span></button>
          </div>

          <!-- 高危删除二次确认模态层 -->
          <div id="ai-confirm-mask" class="ai-confirm-mask" hidden>
            <div class="ai-confirm-box" role="alertdialog" aria-modal="true">
              <div class="ai-confirm-title" data-i18n="ai.confirmTitle">确认操作</div>
              <div id="ai-confirm-msg" class="ai-confirm-msg"></div>
              <div class="ai-confirm-actions">
                <button type="button" id="ai-confirm-cancel" class="secondary small" data-i18n="ai.cancel">取消</button>
                <button type="button" id="ai-confirm-ok" class="danger small" data-i18n="ai.confirmOk">确认删除</button>
              </div>
            </div>
          </div>
        </section>
      `;

      this.panel = this.root.querySelector("#ai-assistant-dialog");
      const cidPill = this.panel.querySelector("#ai-client-pill");
      if (cidPill) cidPill.textContent = this.clientId;
      this._renderQuickChips();
      this._bindInternalEvents();
      this._syncLabels();
    },

    _applyLayoutVars() {
      if (!this.panel) return;
      this.panel.style.setProperty("--ai-sb-w", `${this.sidebarWidth}px`);
      this.panel.style.setProperty("--ai-split-log-w", `${this.splitLogPct}%`);
      const shell = this.panel.querySelector("#ai-body-shell");
      if (shell) shell.classList.toggle("is-sb-hidden", !this.sidebarOpen);
      this.panel.querySelector("#ai-toggle-sidebar")?.classList.toggle("is-active", this.sidebarOpen);
    },

    _updateSplitAvailability() {
      if (!this.panel) return;
      const w = this.panel.getBoundingClientRect().width || 880;
      const canSplit = w >= 760;
      const splitBtn = this.panel.querySelector("#ai-tab-split");
      if (splitBtn) splitBtn.hidden = !canSplit;
      if (!canSplit && this.activeTab === "split") {
        this._switchTab("result");
      }
    },

    _switchTab(nextTab) {
      if (!this.panel) return;
      const w = this.panel.getBoundingClientRect().width || 880;
      const canSplit = w >= 760;
      const tab = nextTab === "split" ? (canSplit ? "split" : "result") : (nextTab === "result" ? "result" : "log");
      this.activeTab = tab;

      const isLog = tab === "log";
      const isRes = tab === "result";
      const isSplit = tab === "split";
      const q = (s) => this.panel.querySelector(s);

      q("#ai-stage-body")?.classList.toggle("is-split", isSplit);
      q("#ai-tab-log")?.classList.toggle("is-active", isLog);
      q("#ai-tab-result")?.classList.toggle("is-active", isRes);
      q("#ai-tab-split")?.classList.toggle("is-active", isSplit);
      q("#ai-tab-log")?.setAttribute("aria-selected", String(isLog));
      q("#ai-tab-result")?.setAttribute("aria-selected", String(isRes));
      q("#ai-tab-split")?.setAttribute("aria-selected", String(isSplit));

      q("#ai-pane-log")?.classList.toggle("is-active", isLog || isSplit);
      q("#ai-pane-result")?.classList.toggle("is-active", isRes || isSplit);

      const tools = q("#ai-result-tools");
      if (tools) tools.hidden = !((isRes || isSplit) && Boolean(this._getSelectedItem()));
      if (isLog || isSplit) this._scrollToBottom();
    },

    _getSelectedItem() {
      if (!this.selectedItemId) return null;
      return this.items.find((it) => it.id === this.selectedItemId) || null;
    },

    _quickPrompts() {
      return [
        {
          id: "inspect_table",
          label: tr("ai.quickInspectTable", "当前表体检"),
          prompt: tr("ai.quickInspectTablePrompt", "请对当前数据表执行完整性校验、抽样查看前 10 条数据，总结字段分布、空值或潜在异常。"),
        },
        {
          id: "anomaly",
          label: tr("ai.quickAnomaly", "异常值筛查"),
          prompt: tr("ai.quickAnomalyPrompt", "请结合当前表结构，编写并执行只读 SQL 筛查关键数值列的极值、异常值或空值，并给出可复用的查询 SQL。"),
        },
        {
          id: "explain_sql",
          label: tr("ai.quickExplain", "SQL 诊断"),
          prompt: tr("ai.quickExplainPrompt", "请分析当前 SQL 输入框（或针对当前表的主键/常用筛选项）的执行计划，判断是否走索引并给出优化建议。"),
        },
        {
          id: "db_overview",
          label: tr("ai.quickDbOverview", "全库巡检"),
          prompt: tr("ai.quickDbOverviewPrompt", "请列出当前数据库的所有表及记录数，并对运维状态和近期错误日志做一次简要体检。"),
        },
        {
          id: "audit_logs",
          label: tr("ai.quickLogs", "变更复盘"),
          prompt: tr("ai.quickLogsPrompt", "请查询当前库最近 20 条审计日志，重点汇总写操作、结构变更与失败记录。"),
        },
      ];
    },

    _renderQuickChips() {
      const bar = this.panel?.querySelector("#ai-quick-bar");
      if (!bar) return;
      const chips = this._quickPrompts();
      bar.innerHTML = chips.map((c) => `<button type="button" class="ai-chip" data-ai-quick="${c.id}">${escapeHtml(c.label)}</button>`).join("");
      bar.querySelectorAll(".ai-chip").forEach((btn) => {
        btn.addEventListener("click", () => {
          const item = chips.find((c) => c.id === btn.dataset.aiQuick);
          if (!item) return;
          this._submitOrQueue(item.prompt);
        });
      });
    },

    _bindInternalEvents() {
      const q = (sel) => this.panel.querySelector(sel);

      q("#ai-close-btn").addEventListener("click", () => this.hide());
      q("#ai-toggle-sidebar").addEventListener("click", () => {
        this.sidebarOpen = !this.sidebarOpen;
        localStorage.setItem(SB_OPEN_KEY, this.sidebarOpen ? "1" : "0");
        this._applyLayoutVars();
        requestAnimationFrame(() => this._syncSidebarIndicator(true));
      });
      q("#ai-sb-close").addEventListener("click", () => {
        this.sidebarOpen = false;
        localStorage.setItem(SB_OPEN_KEY, "0");
        this._applyLayoutVars();
      });
      q("#ai-sb-clear-all").addEventListener("click", () => this._confirmClearAllHistory());

      q("#ai-toggle-max").addEventListener("click", () => {
        this.maximized = !this.maximized;
        this.panel.classList.toggle("is-maximized", this.maximized);
        requestAnimationFrame(() => {
          this._updateSplitAvailability();
          this._syncSidebarIndicator(true);
        });
      });
      q("#ai-toggle-config").addEventListener("click", () => this._toggleConfigDrawer());
      q("#ai-key-status-btn").addEventListener("click", () => this._toggleConfigDrawer(true));
      q("#ai-new-session").addEventListener("click", () => this._startFreshSession());

      q("#ai-tab-log").addEventListener("click", () => this._switchTab("log"));
      q("#ai-tab-result").addEventListener("click", () => this._switchTab("result"));
      q("#ai-tab-split").addEventListener("click", () => this._switchTab(this.activeTab === "split" ? "result" : "split"));

      q("#ai-res-prev").addEventListener("click", () => this._stepResult(-1));
      q("#ai-res-next").addEventListener("click", () => this._stepResult(1));
      q("#ai-res-mode").addEventListener("click", () => {
        this.resultShowSource = !this.resultShowSource;
        this._renderResultPane(this._getSelectedItem());
      });
      q("#ai-res-copy").addEventListener("click", () => {
        const it = this._getSelectedItem();
        if (it?.answer) copyText(it.answer, this.bridge.notice);
      });
      q("#ai-res-print").addEventListener("click", () => this._printActiveResult());
      q("#ai-res-open").addEventListener("click", () => this._openResultInNewTab());
      q("#ai-res-download").addEventListener("click", () => this._downloadActiveResult());

      // 模型 / 权限 / 步数 / 温度：个人偏好保存在本浏览器 localStorage，不覆盖其他并发用户
      q("#ai-model-select").addEventListener("change", (e) => {
        saveLocalPrefs({ model: e.target.value });
      });
      q("#ai-perm-select").addEventListener("change", (e) => {
        saveLocalPrefs({ permission_mode: e.target.value });
      });
      q("#ai-cfg-maxsteps").addEventListener("change", (e) => {
        saveLocalPrefs({ max_steps: Number(e.target.value || 8) });
      });
      q("#ai-cfg-temp").addEventListener("change", (e) => {
        saveLocalPrefs({ temperature: Number(e.target.value || 0.2) });
      });

      q("#ai-cfg-save").addEventListener("click", () => this._saveConfig());
      q("#ai-cfg-test").addEventListener("click", () => this._testConfig());
      q("#ai-cfg-clear-key").addEventListener("click", () => this._clearApiKey());

      q("#ai-send-btn").addEventListener("click", () => this._handleSendInput());
      q("#ai-stop-btn").addEventListener("click", () => this._stopActiveRun());
      q("#ai-queue-head").addEventListener("click", () => {
        this.queueCollapsed = !this.queueCollapsed;
        this._renderQueuePanel();
      });

      // 历史搜索与过滤
      let searchTimer = null;
      q("#ai-sb-search").addEventListener("input", () => {
        clearTimeout(searchTimer);
        searchTimer = setTimeout(() => this._renderHistorySidebar(true), 120);
      });
      q("#ai-sb-time").addEventListener("change", () => this._renderHistorySidebar(true));
      q("#ai-sb-status").addEventListener("change", () => this._renderHistorySidebar(true));
      q("#ai-sb-reset").addEventListener("click", () => {
        q("#ai-sb-search").value = "";
        q("#ai-sb-time").value = "all";
        q("#ai-sb-status").value = "all";
        this._renderHistorySidebar(true);
      });
      q("#ai-sb-list").addEventListener("scroll", () => this._syncSidebarIndicator(true), { passive: true });
      q("#ai-hist-sidebar").addEventListener("contextmenu", (ev) => this._openContextMenu(ev, null));

      // 右键菜单动作
      q("#ai-ctx-reuse").addEventListener("click", () => {
        const it = this.items.find((x) => x.id === this.ctxMenuItemId);
        this._closeContextMenu();
        if (!it) return;
        const inp = q("#ai-prompt-input");
        inp.value = it.prompt || "";
        inp.focus();
        inp.setSelectionRange(inp.value.length, inp.value.length);
      });
      q("#ai-ctx-del-one").addEventListener("click", () => {
        const it = this.items.find((x) => x.id === this.ctxMenuItemId);
        this._closeContextMenu();
        if (it) this._confirmDeleteItem(it);
      });
      q("#ai-ctx-del-filtered").addEventListener("click", () => {
        this._closeContextMenu();
        const { filtered } = this._getFilteredHistory();
        const deletable = filtered.filter((it) => it.status !== "working");
        if (!deletable.length) return;
        this._openConfirm(
          tr("ai.confirmDelFiltered", "确定删除当前筛选出的 {n} 条历史指令？", { n: deletable.length }),
          () => this._deleteItems(deletable.map((d) => d.id))
        );
      });
      q("#ai-ctx-clear-all").addEventListener("click", () => {
        this._closeContextMenu();
        this._confirmClearAllHistory();
      });

      // 确认弹窗
      q("#ai-confirm-cancel").addEventListener("click", () => this._closeConfirm());
      q("#ai-confirm-ok").addEventListener("click", () => {
        const fn = this.confirmCallback;
        this._closeConfirm();
        if (fn) fn();
      });
      q("#ai-confirm-mask").addEventListener("click", (e) => {
        if (e.target === q("#ai-confirm-mask")) this._closeConfirm();
      });

      // 输入框 Enter 发送/排队 + ↑↓ 翻历史
      const promptInput = q("#ai-prompt-input");
      promptInput.addEventListener("input", () => {
        this.inputHistIndex = -1;
      });
      promptInput.addEventListener("keydown", (event) => {
        if (event.isComposing) return;
        if (event.key === "Enter" && !event.shiftKey) {
          event.preventDefault();
          this._handleSendInput();
          return;
        }
        if ((event.key === "ArrowUp" || event.key === "ArrowDown") && !event.shiftKey && !event.ctrlKey && !event.altKey) {
          const val = promptInput.value;
          const pos = promptInput.selectionStart ?? 0;
          const onFirstLine = pos === (promptInput.selectionEnd ?? pos) && val.slice(0, pos).indexOf("\n") === -1;
          if (event.key === "ArrowUp") {
            if (this.inputHistIndex === -1 && !onFirstLine) return;
            if (this.inputHistIndex === -1) {
              const hist = this.items.map((it) => it.prompt).filter(Boolean);
              if (!hist.length) return;
              this.inputHistSnap = hist;
              this.inputHistDraft = val;
              this.inputHistIndex = hist.length - 1;
            } else if (this.inputHistIndex > 0) {
              this.inputHistIndex -= 1;
            }
            event.preventDefault();
            promptInput.value = this.inputHistSnap[this.inputHistIndex] || "";
            promptInput.setSelectionRange(promptInput.value.length, promptInput.value.length);
          } else if (event.key === "ArrowDown" && this.inputHistIndex !== -1) {
            event.preventDefault();
            if (this.inputHistIndex < this.inputHistSnap.length - 1) {
              this.inputHistIndex += 1;
              promptInput.value = this.inputHistSnap[this.inputHistIndex] || "";
            } else {
              this.inputHistIndex = -1;
              promptInput.value = this.inputHistDraft;
            }
            promptInput.setSelectionRange(promptInput.value.length, promptInput.value.length);
          }
        }
      });

      // 消息流滚动检测与回到底部
      const msgBox = q("#ai-messages");
      msgBox.addEventListener("scroll", () => this._updateScrollBottomBtn(), { passive: true });
      q("#ai-scroll-bottom").addEventListener("click", () => this._scrollToBottom(true));

      // 代码块与审批按钮事件委托（同时作用于日志页和结果页）
      const delegateClick = (event) => {
        const copyBtn = event.target.closest("[data-ai-code-copy]");
        if (copyBtn) {
          const scopeEl = copyBtn.closest("[data-code-scope]");
          const entry = this._lookupCodeBlock(scopeEl?.dataset.codeScope, Number(copyBtn.dataset.aiCodeCopy));
          if (entry) copyText(entry.code, this.bridge.notice);
          return;
        }
        const fillBtn = event.target.closest("[data-ai-sql-fill]");
        if (fillBtn) {
          const scopeEl = fillBtn.closest("[data-code-scope]");
          const entry = this._lookupCodeBlock(scopeEl?.dataset.codeScope, Number(fillBtn.dataset.aiSqlFill));
          if (entry && this.bridge.fillSql) this.bridge.fillSql(entry.code, { runNow: false });
          return;
        }
        const runBtn = event.target.closest("[data-ai-sql-run]");
        if (runBtn) {
          const scopeEl = runBtn.closest("[data-code-scope]");
          const entry = this._lookupCodeBlock(scopeEl?.dataset.codeScope, Number(runBtn.dataset.aiSqlRun));
          if (entry && this.bridge.fillSql) this.bridge.fillSql(entry.code, { runNow: true });
          return;
        }
        const viewResBtn = event.target.closest("[data-ai-view-result]");
        if (viewResBtn) {
          const it = this.items.find((x) => x.id === viewResBtn.dataset.aiViewResult);
          if (it) this._openItemInResult(it, true);
          return;
        }
        const retryBtn = event.target.closest("[data-ai-retry-item]");
        if (retryBtn) {
          const it = this.items.find((x) => x.id === retryBtn.dataset.aiRetryItem);
          if (it?.prompt) this._submitOrQueue(it.prompt, { model: it.model, permissionMode: it.permissionMode });
          return;
        }
        const copyAnsBtn = event.target.closest("[data-ai-copy-answer]");
        if (copyAnsBtn) {
          const it = this.items.find((x) => x.id === copyAnsBtn.dataset.aiCopyAnswer);
          if (it?.answer) copyText(it.answer, this.bridge.notice);
          return;
        }
        const approveBtn = event.target.closest("[data-ai-approval-decision]");
        if (approveBtn) {
          const card = approveBtn.closest("[data-approval-id]");
          if (!card || card.dataset.resolved === "1") return;
          const reason = (card.querySelector(".ai-approval-reason")?.value || "").trim();
          this._submitApproval(card, card.dataset.approvalId, approveBtn.dataset.aiApprovalDecision, reason);
        }
      };
      msgBox.addEventListener("click", delegateClick);
      q("#ai-result-viewport").addEventListener("click", delegateClick);

      // 全局快捷键与点击关闭右键菜单
      document.addEventListener("click", () => this._closeContextMenu());
      document.addEventListener("keydown", (event) => {
        if ((event.ctrlKey || event.metaKey) && event.shiftKey && event.key.toLowerCase() === "a") {
          event.preventDefault();
          this.toggle();
          return;
        }
        if (!this.open) return;
        if (event.key === "Escape") {
          if (!q("#ai-confirm-mask").hidden) { this._closeConfirm(); return; }
          if (!q("#ai-ctx-menu").hidden) { this._closeContextMenu(); return; }
          const active = document.activeElement;
          if (active && this.panel.contains(active)) this.hide();
          return;
        }
        if (event.altKey && !event.ctrlKey && !event.metaKey) {
          if (event.key === "1") { event.preventDefault(); this._switchTab("log"); }
          else if (event.key === "2") { event.preventDefault(); this._switchTab("result"); }
          else if (event.key.toLowerCase() === "s") { event.preventDefault(); this._switchTab(this.activeTab === "split" ? "result" : "split"); }
          else if (event.key === "ArrowLeft") { event.preventDefault(); this._stepResult(-1); }
          else if (event.key === "ArrowRight") { event.preventDefault(); this._stepResult(1); }
        }
      });
    },

    _lookupCodeBlock(scopeKey, idx) {
      const arr = this.codeStore.get(scopeKey);
      return arr && arr[idx] ? arr[idx] : null;
    },

    _openConfirm(message, onOk) {
      const mask = this.panel.querySelector("#ai-confirm-mask");
      this.panel.querySelector("#ai-confirm-msg").textContent = message;
      this.confirmCallback = onOk;
      mask.hidden = false;
      this.panel.querySelector("#ai-confirm-cancel")?.focus();
    },

    _closeConfirm() {
      this.panel.querySelector("#ai-confirm-mask").hidden = true;
      this.confirmCallback = null;
    },

    _openContextMenu(ev, item) {
      ev.preventDefault();
      ev.stopPropagation();
      const menu = this.panel.querySelector("#ai-ctx-menu");
      this.ctxMenuItemId = item ? item.id : null;
      const isWorking = item && item.status === "working";
      menu.querySelector("#ai-ctx-reuse").hidden = !item;
      menu.querySelector("#ai-ctx-del-one").hidden = !item || isWorking;

      const { filtered, total } = this._getFilteredHistory();
      const deletableFiltered = filtered.filter((it) => it.status !== "working");
      const showFiltered = deletableFiltered.length > 0 && filtered.length < total;
      const delFilteredBtn = menu.querySelector("#ai-ctx-del-filtered");
      delFilteredBtn.hidden = !showFiltered;
      if (showFiltered) {
        menu.querySelector("#ai-ctx-del-filtered-txt").textContent = tr("ai.ctxDelFiltered", "删除当前筛选 ({n} 条)", { n: deletableFiltered.length });
      }

      menu.hidden = false;
      const panelRect = this.panel.getBoundingClientRect();
      const mw = menu.offsetWidth || 164;
      const mh = menu.offsetHeight || 120;
      const left = Math.max(8, Math.min(panelRect.width - mw - 8, ev.clientX - panelRect.left));
      const top = Math.max(8, Math.min(panelRect.height - mh - 8, ev.clientY - panelRect.top));
      menu.style.left = `${left}px`;
      menu.style.top = `${top}px`;
    },

    _closeContextMenu() {
      const menu = this.panel?.querySelector("#ai-ctx-menu");
      if (menu) menu.hidden = true;
      this.ctxMenuItemId = null;
    },

    _toggleConfigDrawer(force) {
      const drawer = this.panel.querySelector("#ai-config-drawer");
      if (!drawer) return;
      this.configOpen = typeof force === "boolean" ? force : !this.configOpen;
      drawer.hidden = !this.configOpen;
      this.panel.querySelector("#ai-toggle-config")?.classList.toggle("is-active", this.configOpen);
      if (this.configOpen) this._refreshConfig();
    },

    async _refreshConfig() {
      try {
        const cfg = await this._apiJson("/api/ai/config");
        this.config = cfg;
        this._applyConfigToUi(cfg);
      } catch (err) {
        this._setConfigFeedback(err.message || "加载配置失败", true);
      }
    },

    _applyConfigToUi(cfg) {
      if (!cfg || !this.panel) return;
      const q = (sel) => this.panel.querySelector(sel);
      const localPrefs = loadLocalPrefs();
      const chosenModel = localPrefs.model || cfg.model || "deepseek-chat";
      const chosenPerm = cfg.server_mcp_readonly ? "readonly" : (localPrefs.permission_mode || cfg.permission_mode || "supervised");
      const chosenSteps = localPrefs.max_steps || cfg.max_steps || 8;
      const chosenTemp = localPrefs.temperature ?? cfg.temperature ?? 0.2;

      const modelSel = q("#ai-model-select");
      if (modelSel) {
        if (!Array.from(modelSel.options).some((o) => o.value === chosenModel)) {
          const opt = document.createElement("option");
          opt.value = chosenModel;
          opt.textContent = chosenModel;
          modelSel.appendChild(opt);
        }
        modelSel.value = chosenModel;
      }
      const permSel = q("#ai-perm-select");
      if (permSel) {
        permSel.value = chosenPerm;
        permSel.disabled = Boolean(cfg.server_mcp_readonly);
      }
      const keyInput = q("#ai-cfg-apikey");
      if (keyInput && document.activeElement !== keyInput) {
        keyInput.value = "";
        keyInput.placeholder = cfg.has_api_key
          ? `${cfg.api_key_masked} (${cfg.api_key_source === "env" ? "ENV" : "Saved"})`
          : "sk-...";
      }
      const baseInput = q("#ai-cfg-baseurl");
      if (baseInput && document.activeElement !== baseInput) baseInput.value = cfg.base_url || "https://api.deepseek.com";
      const stepsSel = q("#ai-cfg-maxsteps");
      if (stepsSel) stepsSel.value = String(chosenSteps);
      const tempSel = q("#ai-cfg-temp");
      if (tempSel) tempSel.value = String(chosenTemp);

      const badge = q("#ai-key-status-btn");
      if (badge) {
        badge.classList.toggle("is-ready", Boolean(cfg.has_api_key));
        badge.classList.toggle("is-missing", !cfg.has_api_key);
        badge.textContent = cfg.has_api_key
          ? `DeepSeek · ${cfg.api_key_masked}`
          : tr("ai.keyMissing", "未配置 Key");
      }
      const metrics = q("#ai-run-metrics");
      if (metrics && !this.running) {
        metrics.textContent = `Harness · ${cfg.tools_count || 25} Tools · ${cfg.active_runs || 0}/${cfg.max_concurrent_runs || 64}`;
      }
    },

    _setConfigFeedback(text, isError = false) {
      const el = this.panel?.querySelector("#ai-cfg-feedback");
      if (!el) return;
      el.textContent = text || "";
      el.classList.toggle("is-error", Boolean(isError));
    },

    async _saveConfig() {
      const q = (sel) => this.panel.querySelector(sel);
      const payload = {
        base_url: q("#ai-cfg-baseurl").value.trim() || "https://api.deepseek.com",
        model: q("#ai-model-select").value,
        permission_mode: q("#ai-perm-select").value,
        max_steps: Number(q("#ai-cfg-maxsteps").value || 8),
        temperature: Number(q("#ai-cfg-temp").value || 0.2),
      };
      const rawKey = q("#ai-cfg-apikey").value.trim();
      if (rawKey) payload.api_key = rawKey;
      try {
        const cfg = await this._apiJson("/api/ai/config", "PUT", payload);
        this.config = cfg;
        saveLocalPrefs({
          model: payload.model,
          permission_mode: payload.permission_mode,
          max_steps: payload.max_steps,
          temperature: payload.temperature,
        });
        this._applyConfigToUi(cfg);
        this._setConfigFeedback(tr("ai.cfgSaved", "配置已保存"), false);
      } catch (err) {
        this._setConfigFeedback(err.message || "保存失败", true);
      }
    },

    async _clearApiKey() {
      try {
        const cfg = await this._apiJson("/api/ai/config", "PUT", { clear_api_key: true });
        this.config = cfg;
        this._applyConfigToUi(cfg);
        this._setConfigFeedback(tr("ai.cfgKeyCleared", "已清除已保存 Key"), false);
      } catch (err) {
        this._setConfigFeedback(err.message || "清除失败", true);
      }
    },

    async _testConfig() {
      const q = (sel) => this.panel.querySelector(sel);
      const payload = {
        base_url: q("#ai-cfg-baseurl").value.trim() || "https://api.deepseek.com",
        model: q("#ai-model-select").value,
      };
      const rawKey = q("#ai-cfg-apikey").value.trim();
      if (rawKey) payload.api_key = rawKey;
      this._setConfigFeedback(tr("ai.cfgTesting", "正在测试 DeepSeek 连通性…"), false);
      try {
        const res = await this._apiJson("/api/ai/test", "POST", payload);
        this._setConfigFeedback(tr("ai.cfgTestOk", "连通成功 · {ms} ms ({model})", { ms: res.latency_ms, model: res.model }), false);
      } catch (err) {
        this._setConfigFeedback(err.message || "连通失败", true);
      }
    },

    _syncContextBar() {
      const pill = this.panel?.querySelector("#ai-context-pill");
      if (!pill) return;
      const ctx = this.bridge.getContext ? this.bridge.getContext() : {};
      const parts = [ctx.workspace || ".", ctx.database || tr("ai.ctxNoDb", "未选库"), ctx.table || tr("ai.ctxNoTable", "未选表")];
      pill.textContent = parts.join(" / ");
      pill.title = parts.join(" / ");
    },

    _syncLabels() {
      if (!this.panel) return;
      if (window.rtdbI18n && typeof window.rtdbI18n.translateTree === "function") {
        window.rtdbI18n.translateTree(this.panel);
      }
      this._renderQuickChips();
      this._syncContextBar();
      this._renderHistorySidebar(true);
      this._renderQueuePanel();
      if (this.config) this._applyConfigToUi(this.config);
    },

    async _startFreshSession() {
      if (this.sessionId) {
        this._apiJson(`/api/ai/sessions/${encodeURIComponent(this.sessionId)}`, "DELETE").catch(() => {});
      }
      this.sessionId = null;
      this.bridge.notice?.(tr("ai.newSessionDone", "已开启新对话上下文（历史记录保留）"), "ok");
    },

    /* ==================== 历史侧边栏过滤、渲染与删除 ==================== */
    _getFilteredHistory() {
      const q = (s) => this.panel?.querySelector(s);
      const kw = (q("#ai-sb-search")?.value || "").trim().toLowerCase();
      const timeMode = q("#ai-sb-time")?.value || "all";
      const statusMode = q("#ai-sb-status")?.value || "all";
      const now = Date.now();
      let minTs = 0;
      if (timeMode === "today") {
        const d = new Date(); d.setHours(0, 0, 0, 0); minTs = d.getTime();
      } else if (timeMode === "24h") minTs = now - 24 * 3600 * 1000;
      else if (timeMode === "7d") minTs = now - 7 * 24 * 3600 * 1000;
      else if (timeMode === "30d") minTs = now - 30 * 24 * 3600 * 1000;

      const reversed = this.items.slice().reverse();
      const filtered = reversed.filter((it) => {
        if (minTs && (it.createdAt || 0) < minTs) return false;
        if (statusMode !== "all" && it.status !== statusMode) return false;
        if (!kw) return true;
        const steerStr = (it.steers || []).map((s) => s.text).join(" ");
        return `${it.prompt || ""} ${steerStr} ${it.answer || ""} ${it.context?.table || ""}`.toLowerCase().includes(kw);
      });
      return { filtered, total: reversed.length, kw };
    },

    _renderHistorySidebar(instantIndicator = false) {
      const listEl = this.panel?.querySelector("#ai-sb-list");
      const countEl = this.panel?.querySelector("#ai-sb-count");
      const resetBtn = this.panel?.querySelector("#ai-sb-reset");
      if (!listEl) return;

      const { filtered, total, kw } = this._getFilteredHistory();
      if (countEl) countEl.textContent = filtered.length === total ? String(total) : `${filtered.length}/${total}`;
      if (resetBtn) {
        const hasFilter = Boolean(
          kw || (this.panel.querySelector("#ai-sb-time")?.value || "all") !== "all"
          || (this.panel.querySelector("#ai-sb-status")?.value || "all") !== "all"
        );
        resetBtn.hidden = !hasFilter;
      }

      let indEl = listEl.querySelector("#ai-sb-indicator");
      listEl.innerHTML = "";
      if (!indEl) {
        indEl = document.createElement("div");
        indEl.id = "ai-sb-indicator";
        indEl.className = "ai-sb-indicator";
      }
      listEl.appendChild(indEl);

      if (!filtered.length) {
        const empty = document.createElement("div");
        empty.className = "ai-sb-empty";
        empty.textContent = tr("ai.histEmpty", "暂无历史指令");
        listEl.appendChild(empty);
        this._syncSidebarIndicator(true);
        this._updateResultNav();
        return;
      }

      const frag = document.createDocumentFragment();
      for (const item of filtered) {
        const isSel = item.id === this.selectedItemId;
        const card = document.createElement("div");
        card.className = `ai-sb-item${isSel ? " is-selected" : ""}`;
        card.dataset.itemId = item.id;
        card.setAttribute("role", "option");
        card.setAttribute("tabindex", "0");
        card.setAttribute("aria-selected", String(isSel));

        const statusCls = item.status === "working" ? "is-work" : (item.status === "error" || item.status === "cancelled" ? "is-err" : "is-done");
        const statusTxt = item.status === "working"
          ? tr("ai.statusWorking", "处理中")
          : (item.status === "cancelled"
            ? tr("ai.statusCancelled", "已中止")
            : (item.status === "error" ? tr("ai.statusError", "失败") : (extractEmbeddedHtml(item.answer) ? "HTML" : "MD")));
        const steers = item.steers || [];
        const steersHtml = steers.length
          ? `<div class="ai-sb-steers">${steers.map((s) => `<div class="ai-sb-steer"><span class="ai-steer-mark">↳</span>${highlightKwHtml(s.text, kw)}</div>`).join("")}</div>`
          : "";
        const brief = stripMdBrief(item.answer || item.errorText || "") || (item.status === "working" ? tr("ai.statusWorking", "处理中…") : "—");
        const delBtnHtml = item.status === "working"
          ? ""
          : `<button type="button" class="ai-sb-del" title="${escapeHtml(tr("ai.ctxDelOne", "删除该条历史"))}">${ICONS.trash}</button>`;

        card.innerHTML = `
          <div class="ai-sb-item-head">
            <div class="ai-sb-q">${highlightKwHtml(item.prompt || "—", kw)}</div>
            ${delBtnHtml}
          </div>
          ${steersHtml}
          <div class="ai-sb-ans">${highlightKwHtml(brief, kw)}</div>
          <div class="ai-sb-meta">
            <span>${escapeHtml(formatShortDate(item.createdAt))}</span>
            <span class="ai-sb-badges">
              ${steers.length ? `<span class="ai-mini-pill">+${steers.length}</span>` : ""}
              <span class="ai-sb-badge ${statusCls}">${escapeHtml(statusTxt)}</span>
            </span>
          </div>
        `;
        card.querySelector(".ai-sb-del")?.addEventListener("click", (ev) => {
          ev.stopPropagation();
          this._confirmDeleteItem(item);
        });
        card.addEventListener("click", () => this._openItemInResult(item, this.activeTab !== "split"));
        card.addEventListener("keydown", (ev) => {
          if (ev.key === "Enter" || ev.key === " ") {
            ev.preventDefault();
            this._openItemInResult(item, this.activeTab !== "split");
          }
        });
        card.addEventListener("contextmenu", (ev) => this._openContextMenu(ev, item));
        frag.appendChild(card);
      }
      listEl.appendChild(frag);
      this._updateResultNav();
      requestAnimationFrame(() => this._syncSidebarIndicator(instantIndicator));
    },

    _syncSidebarIndicator(instant = false) {
      const listEl = this.panel?.querySelector("#ai-sb-list");
      const indEl = this.panel?.querySelector("#ai-sb-indicator");
      if (!listEl || !indEl) return;
      const active = listEl.querySelector(".ai-sb-item.is-selected");
      if (!active) {
        indEl.style.opacity = "0";
        return;
      }
      const listRect = listEl.getBoundingClientRect();
      const itemRect = active.getBoundingClientRect();
      const y = itemRect.top - listRect.top + listEl.scrollTop + 5;
      const h = Math.max(14, itemRect.height - 10);
      if (instant) indEl.style.transition = "none";
      indEl.style.transform = `translate3d(0, ${Math.round(y)}px, 0)`;
      indEl.style.height = `${Math.round(h)}px`;
      indEl.style.opacity = "1";
      if (instant) {
        indEl.getBoundingClientRect();
        indEl.style.transition = "";
      }
    },

    _confirmDeleteItem(item) {
      if (!item || item.status === "working") return;
      const brief = (item.prompt || "—").slice(0, 48);
      this._openConfirm(
        `${tr("ai.confirmDelOne", "确定删除该条历史指令及结果？")}\n「${brief}」`,
        () => this._deleteItems([item.id])
      );
    },

    _confirmClearAllHistory() {
      const deletable = this.items.filter((it) => it.status !== "working");
      if (!deletable.length) return;
      this._openConfirm(
        tr("ai.confirmClearAll", "确定清空全部 {n} 条历史指令与结果缓存？（执行中的任务会保留）", { n: deletable.length }),
        () => this._deleteItems(deletable.map((it) => it.id))
      );
    },

    async _deleteItems(ids) {
      const idSet = new Set(ids);
      this.items = this.items.filter((it) => !idSet.has(it.id) || it.status === "working");
      for (const id of idSet) {
        await aiDb.deleteItem(id);
      }
      if (this.selectedItemId && idSet.has(this.selectedItemId)) {
        const fallback = this.items.slice().reverse().find((it) => it.status === "done");
        this.selectedItemId = fallback ? fallback.id : null;
        this._renderResultPane(fallback || null);
      }
      this._renderHistorySidebar(true);
      this._renderLogFeed(false);
      this._updateTabBadges();
    },

    /* ==================== 独立结果直览页 ==================== */
    _openItemInResult(item, switchToResult = true) {
      if (!item) return;
      this.selectedItemId = item.id;
      this.resultShowSource = false;
      this._renderResultPane(item);
      this._renderHistorySidebar(false);
      this._updateTabBadges();
      if (switchToResult && this.activeTab !== "split") {
        this._switchTab("result");
      } else {
        const tools = this.panel.querySelector("#ai-result-tools");
        if (tools) tools.hidden = !(this.activeTab === "result" || this.activeTab === "split");
      }
    },

    _updateResultNav() {
      const prevBtn = this.panel?.querySelector("#ai-res-prev");
      const nextBtn = this.panel?.querySelector("#ai-res-next");
      if (!prevBtn || !nextBtn) return;
      const { filtered } = this._getFilteredHistory();
      const idx = filtered.findIndex((it) => it.id === this.selectedItemId);
      prevBtn.disabled = filtered.length <= 1 || idx <= 0;
      nextBtn.disabled = filtered.length <= 1 || idx < 0 || idx >= filtered.length - 1;
    },

    _stepResult(delta) {
      const { filtered } = this._getFilteredHistory();
      if (!filtered.length) return;
      let idx = filtered.findIndex((it) => it.id === this.selectedItemId);
      idx = idx < 0 ? 0 : idx + delta;
      if (idx < 0 || idx >= filtered.length) return;
      this._openItemInResult(filtered[idx], this.activeTab !== "split");
    },

    _renderResultPane(item) {
      const vp = this.panel?.querySelector("#ai-result-viewport");
      const titleEl = this.panel?.querySelector("#ai-res-title");
      const modeBtn = this.panel?.querySelector("#ai-res-mode");
      const openBtn = this.panel?.querySelector("#ai-res-open");
      const toolsEl = this.panel?.querySelector("#ai-result-tools");
      if (!vp) return;

      if (!item) {
        vp.innerHTML = `<div class="ai-result-empty">—</div>`;
        if (titleEl) titleEl.textContent = "—";
        if (modeBtn) modeBtn.hidden = true;
        if (openBtn) openBtn.hidden = true;
        if (toolsEl) toolsEl.hidden = true;
        this._updateResultNav();
        return;
      }

      const embed = extractEmbeddedHtml(item.answer || "");
      if (titleEl) {
        titleEl.textContent = item.prompt || "—";
        titleEl.title = item.prompt || "";
      }
      if (modeBtn) {
        modeBtn.hidden = !embed;
        if (embed) modeBtn.textContent = this.resultShowSource ? tr("ai.viewRender", "网页") : tr("ai.viewSource", "原文");
      }
      if (openBtn) openBtn.hidden = !embed;
      if (toolsEl) toolsEl.hidden = !(this.activeTab === "result" || this.activeTab === "split");
      this._updateResultNav();

      if (embed && !this.resultShowSource) {
        vp.innerHTML = "";
        const iframe = document.createElement("iframe");
        iframe.className = "ai-result-iframe";
        iframe.setAttribute("sandbox", "allow-scripts allow-modals");
        iframe.addEventListener("load", () => this._syncResultIframeTheme());
        iframe.srcdoc = injectThemeIntoHtml(embed.html);
        vp.appendChild(iframe);
        return;
      }

      const scopeKey = `res_${item.id}`;
      const blocks = [];
      const bodyMd = renderMarkdown(item.answer || item.errorText || (item.status === "working" ? tr("ai.statusWorking", "处理中…") : "—"), blocks);
      this.codeStore.set(scopeKey, blocks);

      const ctxParts = [item.context?.workspace, item.context?.database, item.context?.table].filter(Boolean).join(" / ");
      const steers = item.steers || [];
      const steerHtml = steers.length
        ? `<div class="ai-res-steers">${steers.map((s) => `<div><span class="ai-steer-mark">↳</span>${escapeHtml(s.text)}</div>`).join("")}</div>`
        : "";
      const metaTags = [
        item.model,
        item.permissionMode,
        item.tools?.length ? `${item.tools.length} tools` : "",
        item.durationMs ? `${item.durationMs}ms` : "",
        item.usage?.total_tokens ? `${item.usage.total_tokens} tok` : "",
      ].filter(Boolean).map((x) => `<span class="ai-mini-pill">${escapeHtml(x)}</span>`).join("");

      vp.innerHTML = `
        <div class="ai-result-doc" data-code-scope="${scopeKey}">
          <div class="ai-result-header-card">
            <div class="ai-result-prompt">${escapeHtml(item.prompt || "—")}</div>
            ${steerHtml}
            <div class="ai-result-meta-row">
              <span>${escapeHtml(formatShortDate(item.createdAt))}${ctxParts ? ` · ${escapeHtml(ctxParts)}` : ""}</span>
              <span class="ai-result-pills">${metaTags}</span>
            </div>
          </div>
          <div class="ai-result-card ai-answer-body">${bodyMd || '<span class="muted">—</span>'}</div>
        </div>
      `;
    },

    _printActiveResult() {
      const iframe = this.panel?.querySelector("#ai-result-viewport iframe.ai-result-iframe");
      if (iframe?.contentWindow) {
        try { iframe.contentWindow.focus(); iframe.contentWindow.print(); return; } catch {}
      }
      const item = this._getSelectedItem();
      if (!item) return;
      const w = window.open("", "_blank");
      if (!w) { window.print(); return; }
      const blocks = [];
      const html = renderMarkdown(item.answer || "", blocks);
      w.document.write(`<!doctype html><html><head><meta charset="utf-8"><title>${escapeHtml(item.prompt || "RTDB AI Result")}</title><style>body{font-family:system-ui,sans-serif;max-width:860px;margin:24px auto;line-height:1.6;color:#111}pre{background:#f5f5f5;padding:10px;border-radius:6px;overflow:auto}table{border-collapse:collapse;width:100%}th,td{border:1px solid #ddd;padding:6px 8px;text-align:left}</style></head><body><h2>${escapeHtml(item.prompt || "")}</h2>${html}</body></html>`);
      w.document.close();
      w.focus();
      setTimeout(() => w.print(), 200);
    },

    _openResultInNewTab() {
      const item = this._getSelectedItem();
      const embed = item ? extractEmbeddedHtml(item.answer || "") : null;
      if (!embed) return;
      const blob = new Blob([injectThemeIntoHtml(embed.html)], { type: "text/html;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      window.open(url, "_blank");
      setTimeout(() => URL.revokeObjectURL(url), 60000);
    },

    _downloadActiveResult() {
      const item = this._getSelectedItem();
      if (!item) return;
      const embed = extractEmbeddedHtml(item.answer || "");
      if (embed) {
        downloadTextFile(embed.html, embed.filename, "text/html;charset=utf-8");
      } else {
        const content = `# ${item.prompt || "RTDB AI Result"}\n\n${item.answer || ""}\n`;
        downloadTextFile(content, `rtdb_ai_${item.id.slice(-6)}.md`, "text/markdown;charset=utf-8");
      }
    },

    /* ==================== 日志流渲染 ==================== */
    _updateTabBadges() {
      const working = this.items.find((it) => it.status === "working");
      const badgeLog = this.panel?.querySelector("#ai-badge-log");
      if (badgeLog) {
        if (working) {
          const sc = (working.steers || []).length;
          badgeLog.textContent = sc ? `${working.logs?.length || 1}·+${sc}` : `${working.logs?.length || 1}`;
          badgeLog.hidden = false;
        } else {
          badgeLog.hidden = true;
        }
      }
      const badgeRes = this.panel?.querySelector("#ai-badge-result");
      const sel = this._getSelectedItem();
      if (badgeRes) {
        if (sel && sel.status === "done") {
          badgeRes.textContent = extractEmbeddedHtml(sel.answer) ? "HTML" : "MD";
          badgeRes.hidden = false;
        } else {
          badgeRes.hidden = true;
        }
      }
      const sendLabel = this.panel?.querySelector("#ai-send-label");
      if (sendLabel) {
        sendLabel.textContent = this.running ? tr("ai.enqueue", "排队") : tr("ai.send", "发送");
      }
    },

    _buildItemLogNodes(item) {
      const frag = document.createDocumentFragment();

      // 用户提问气泡
      const userEl = document.createElement("div");
      userEl.className = "ai-msg ai-msg-user";
      userEl.dataset.itemId = item.id;
      userEl.innerHTML = `
        <div class="ai-msg-meta-row"><span>${escapeHtml(formatClock(item.createdAt))}</span><span class="ai-mini-pill">${escapeHtml(item.model || "")}</span></div>
        <div class="ai-msg-bubble">${escapeHtml(item.prompt || "").replace(/\n/g, "<br>")}</div>
      `;
      frag.appendChild(userEl);

      // 助手响应卡片（含结构化过程步骤 + ↳ 插入子项 + R1 推理 + 工具时间线 + 审批卡 + 正文）
      const scopeKey = `log_${item.id}`;
      const assistEl = document.createElement("div");
      assistEl.className = "ai-msg ai-msg-assistant";
      assistEl.dataset.itemId = item.id;
      assistEl.dataset.codeScope = scopeKey;

      const logs = item.logs || [];
      const steers = item.steers || [];
      const tools = item.tools || [];
      const isWorking = item.status === "working";

      // 1) 结构化步骤清单卡片
      if (isWorking || logs.length > 0 || steers.length > 0) {
        const pBox = document.createElement("div");
        pBox.className = `ai-progress-box${item.collapsed ? " is-collapsed" : ""}`;
        const latestLog = logs.length ? logs[logs.length - 1].text : (isWorking ? tr("ai.statusWorking", "处理中…") : tr("ai.statusDone", "已完成"));
        const statusPillCls = isWorking ? "is-work" : (item.status === "done" ? "is-ok" : "is-err");
        const statusPillTxt = isWorking
          ? `${tr("ai.statusWorking", "处理中")} · ${logs.length}`
          : (item.status === "done" ? `${tr("ai.statusDone", "已完成")} · ${logs.length}` : (item.status === "cancelled" ? tr("ai.statusCancelled", "已中止") : tr("ai.statusError", "失败")));

        pBox.innerHTML = `
          <div class="ai-progress-head">
            <span class="ai-progress-title">
              ${isWorking ? '<span class="ai-spinner"></span>' : `<span class="ai-dot ${statusPillCls}"></span>`}
              <span>${escapeHtml(latestLog)}</span>
            </span>
            <span class="ai-progress-right">
              <span class="ai-ack-pill ${statusPillCls}">${escapeHtml(statusPillTxt)}</span>
              ${steers.length ? `<span class="ai-mini-pill">+${steers.length}</span>` : ""}
              <span class="ai-progress-toggle">${item.collapsed ? "+" : "−"}</span>
            </span>
          </div>
          <div class="ai-step-card">
            ${logs.map((lg, idx) => {
              const isLast = idx === logs.length - 1;
              const kind = (isLast && isWorking) ? "active" : ((isLast && (item.status === "error" || item.status === "cancelled")) ? "err" : "done");
              const ico = kind === "active" ? '<span class="ai-step-dots"><i></i><i></i><i></i><i></i></span>' : (kind === "err" ? ICONS.xCircle : ICONS.checkCircle);
              return `<div class="ai-step-row is-${kind}"><span class="ai-step-left"><span class="ai-step-ico is-${kind}">${ico}</span><span class="ai-step-text">${escapeHtml(lg.text)}</span></span><span class="ai-step-time">${escapeHtml(lg.time || "")}</span></div>`;
            }).join("")}
            ${steers.length ? `
              <div class="ai-step-sub-group">
                <div class="ai-step-sub-head"><span>${escapeHtml(tr("ai.attachedSteers", "附带补充 / 修正"))}</span><span class="ai-mini-pill">${steers.length}</span></div>
                ${steers.map((st) => {
                  const stCls = st.status === "sending" ? "is-work" : (st.status === "failed" ? "is-err" : "is-ok");
                  const stTxt = st.status === "sending"
                    ? tr("ai.steerSending", "提交中")
                    : (st.status === "done" ? tr("ai.steerDone", "已落实") : (st.status === "failed" ? tr("ai.statusError", "失败") : tr("ai.steerInjected", "已注入执行")));
                  return `<div class="ai-step-sub-row"><span class="ai-steer-left"><span class="ai-steer-mark">↳</span><span class="ai-steer-text" title="${escapeHtml(st.text)}">${escapeHtml(st.text)}</span></span><span class="ai-ack-pill ${stCls}">${escapeHtml(stTxt)}</span></div>`;
                }).join("")}
              </div>
            ` : ""}
          </div>
        `;
        pBox.querySelector(".ai-progress-head").addEventListener("click", () => {
          item.collapsed = !item.collapsed;
          pBox.classList.toggle("is-collapsed", item.collapsed);
          pBox.querySelector(".ai-progress-toggle").textContent = item.collapsed ? "+" : "−";
          aiDb.putItem(item);
        });
        assistEl.appendChild(pBox);
      }

      // 2) R1 思考折叠块
      if (item.reasoning) {
        const rBox = document.createElement("details");
        rBox.className = "ai-reasoning";
        rBox.innerHTML = `<summary>${escapeHtml(tr("ai.reasoningTitle", "推理过程"))}</summary><pre class="ai-reasoning-body">${escapeHtml(item.reasoning)}</pre>`;
        assistEl.appendChild(rBox);
      }

      // 3) 工具时间线
      if (tools.length) {
        const tBox = document.createElement("div");
        tBox.className = "ai-tools-timeline";
        for (const tl of tools) {
          const det = document.createElement("details");
          const stateCls = tl.state === "running" ? "is-running" : (tl.isError ? "is-error" : "is-ok");
          det.className = `ai-tool-item ${stateCls} is-risk-${tl.riskLevel || "read"}`;
          const riskTag = tl.riskLevel === "high_risk" ? tr("ai.riskHigh", "高危") : (tl.riskLevel === "write" ? tr("ai.riskWrite", "写入") : tr("ai.riskRead", "只读"));
          const stateTxt = tl.state === "running"
            ? tr("ai.toolRunning", "执行中…")
            : `${tl.isError ? tr("ai.toolErr", "失败") : tr("ai.toolOk", "完成")} · ${tl.durationMs || 0}ms`;
          det.innerHTML = `
            <summary>
              <span class="ai-tool-risk">${escapeHtml(riskTag)}</span>
              <code class="ai-tool-name">${escapeHtml(tl.tool || "")}</code>
              <span class="ai-tool-summary">${escapeHtml(tl.summary || "")}</span>
              <span class="ai-tool-state">${escapeHtml(stateTxt)}</span>
            </summary>
            <div class="ai-tool-detail">
              <div class="ai-tool-kv"><strong>Args</strong><pre>${escapeHtml(JSON.stringify(tl.arguments || {}, null, 2))}</pre></div>
              <div class="ai-tool-kv"><strong>Result</strong><pre>${escapeHtml(tl.preview || "…")}</pre></div>
            </div>
          `;
          tBox.appendChild(det);
        }
        assistEl.appendChild(tBox);
      }

      // 4) 审批挂载槽
      const approvalsHost = document.createElement("div");
      approvalsHost.className = "ai-approvals-host";
      assistEl.appendChild(approvalsHost);

      // 5) 正文 Markdown
      const blocks = [];
      const embed = extractEmbeddedHtml(item.answer || "");
      const bodyText = embed ? embed.textWithoutHtml : (item.answer || "");
      if (bodyText) {
        const ansBox = document.createElement("div");
        ansBox.className = "ai-answer-body";
        ansBox.innerHTML = renderMarkdown(bodyText, blocks);
        assistEl.appendChild(ansBox);
      }
      this.codeStore.set(scopeKey, blocks);

      if (embed) {
        const card = document.createElement("div");
        card.className = "ai-embed-card";
        card.innerHTML = `
          <div class="ai-embed-left"><span class="ai-embed-badge">HTML</span><span class="ai-embed-title">${escapeHtml(embed.title)}</span></div>
          <button type="button" class="small" data-ai-view-result="${item.id}">${escapeHtml(tr("ai.openResult", "查看结果"))}</button>
        `;
        assistEl.appendChild(card);
      }

      if (item.errorText && item.status === "error") {
        const errDiv = document.createElement("div");
        errDiv.className = "ai-error-banner";
        errDiv.textContent = item.errorText;
        assistEl.appendChild(errDiv);
      }

      // 6) 轻量底部操作栏
      if (!isWorking) {
        const bar = document.createElement("div");
        bar.className = "ai-msg-foot-actions";
        if (item.answer) {
          bar.innerHTML += `<button type="button" class="ghost ai-foot-btn" data-ai-view-result="${item.id}">${escapeHtml(tr("ai.openResult", "查看结果"))}</button>`;
          bar.innerHTML += `<button type="button" class="ghost ai-foot-btn" data-ai-copy-answer="${item.id}">${ICONS.copy}<span>${escapeHtml(tr("ai.copy", "复制"))}</span></button>`;
        }
        if (item.status === "error" || item.status === "cancelled") {
          bar.innerHTML += `<button type="button" class="ghost ai-foot-btn" data-ai-retry-item="${item.id}">${ICONS.retry}<span>${escapeHtml(tr("ai.retry", "重试"))}</span></button>`;
        }
        if (bar.innerHTML) assistEl.appendChild(bar);
      }

      frag.appendChild(assistEl);
      return frag;
    },

    _renderLogFeed(autoScroll = false) {
      const box = this.panel?.querySelector("#ai-messages");
      if (!box) return;
      const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 70;
      box.innerHTML = "";
      if (!this.items.length) {
        box.innerHTML = `
          <div class="ai-empty-state">
            <div class="ai-empty-icon">${ICONS.spark}</div>
            <div class="ai-empty-title">${escapeHtml(tr("ai.emptyTitle", "DeepSeek · RTDB Agent Harness"))}</div>
            <div class="ai-empty-tags">
              <span>25 MCP Tools</span>
              <span>${escapeHtml(tr("ai.tagSqlLink", "SQL 联动执行"))}</span>
              <span>${escapeHtml(tr("ai.tagHitl", "高危写审批"))}</span>
              <span>${escapeHtml(tr("ai.tagQueueSteer", "排队 · 插入修正"))}</span>
            </div>
          </div>
        `;
      } else {
        const frag = document.createDocumentFragment();
        for (const it of this.items) frag.appendChild(this._buildItemLogNodes(it));
        box.appendChild(frag);
      }
      this._updateTabBadges();
      if (autoScroll || atBottom) this._scrollToBottom();
      else this._updateScrollBottomBtn();
    },

    _patchItemInLog(item, autoScroll = true) {
      const box = this.panel?.querySelector("#ai-messages");
      if (!box || !item) return;
      const existingAssist = box.querySelector(`.ai-msg-assistant[data-item-id="${item.id}"]`);
      if (!existingAssist) {
        this._renderLogFeed(autoScroll);
        return;
      }
      const prevApprovals = existingAssist.querySelector(".ai-approvals-host");
      const preservedCards = prevApprovals ? Array.from(prevApprovals.children) : [];
      const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 70;

      const built = this._buildItemLogNodes(item);
      const nextAssist = built.querySelector(".ai-msg-assistant");
      if (nextAssist && preservedCards.length) {
        const nextHost = nextAssist.querySelector(".ai-approvals-host");
        preservedCards.forEach((c) => nextHost?.appendChild(c));
      }
      if (nextAssist) existingAssist.replaceWith(nextAssist);
      this._updateTabBadges();
      if (autoScroll || atBottom) this._scrollToBottom();
      else this._updateScrollBottomBtn();
    },

    _updateScrollBottomBtn() {
      const box = this.panel?.querySelector("#ai-messages");
      const btn = this.panel?.querySelector("#ai-scroll-bottom");
      if (!box || !btn) return;
      btn.hidden = (box.scrollHeight - box.scrollTop - box.clientHeight) <= 120;
    },

    _scrollToBottom(smooth = false) {
      const box = this.panel?.querySelector("#ai-messages");
      if (!box) return;
      if (smooth && box.scrollTo) box.scrollTo({ top: box.scrollHeight, behavior: "smooth" });
      else box.scrollTop = box.scrollHeight;
      this._updateScrollBottomBtn();
    },

    /* ==================== 等候指令队列 + 插入当前 (Steer) ==================== */
    _renderQueuePanel() {
      const panel = this.panel?.querySelector("#ai-queue-panel");
      const countEl = this.panel?.querySelector("#ai-queue-count");
      const listEl = this.panel?.querySelector("#ai-queue-list");
      if (!panel || !countEl || !listEl) return;

      const items = this.queuedCommands;
      countEl.textContent = String(items.length);
      panel.hidden = items.length === 0;
      panel.classList.toggle("is-collapsed", this.queueCollapsed);
      listEl.innerHTML = "";
      if (!items.length) return;

      let dragIdx = -1;
      items.forEach((qItem, idx) => {
        const row = document.createElement("div");
        row.className = "ai-queue-item";
        if (items.length > 1) {
          row.draggable = true;
          row.addEventListener("dragstart", (e) => {
            dragIdx = idx;
            row.classList.add("is-dragging");
            e.dataTransfer?.setData("text/plain", String(idx));
          });
          row.addEventListener("dragend", () => {
            dragIdx = -1;
            row.classList.remove("is-dragging");
            listEl.querySelectorAll(".ai-queue-item").forEach((el) => el.classList.remove("drag-top", "drag-bot"));
          });
          row.addEventListener("dragover", (e) => {
            if (dragIdx === -1 || dragIdx === idx) return;
            e.preventDefault();
            const above = (e.clientY - row.getBoundingClientRect().top) < row.offsetHeight / 2;
            row.classList.toggle("drag-top", above);
            row.classList.toggle("drag-bot", !above);
          });
          row.addEventListener("dragleave", () => row.classList.remove("drag-top", "drag-bot"));
          row.addEventListener("drop", (e) => {
            if (dragIdx === -1 || dragIdx === idx) return;
            e.preventDefault();
            const above = (e.clientY - row.getBoundingClientRect().top) < row.offsetHeight / 2;
            let target = above ? idx : idx + 1;
            if (dragIdx < target) target -= 1;
            this._moveQueued(dragIdx, target);
          });
        }

        row.innerHTML = `
          <div class="ai-queue-main">
            <span class="ai-queue-idx">${idx + 1}</span>
            <span class="ai-queue-text" title="${escapeHtml(qItem.text)}">${escapeHtml(qItem.text)}</span>
          </div>
          <div class="ai-queue-actions">
            ${items.length > 1 ? `<button type="button" class="ai-q-btn" data-q-act="up" ${idx === 0 ? "disabled" : ""} title="${escapeHtml(tr("ai.queueUp", "上移"))}">${ICONS.up}</button><button type="button" class="ai-q-btn" data-q-act="down" ${idx === items.length - 1 ? "disabled" : ""} title="${escapeHtml(tr("ai.queueDown", "下移"))}">${ICONS.down}</button>` : ""}
            <button type="button" class="ai-q-btn is-inject" data-q-act="inject" title="${escapeHtml(tr("ai.queueInjectTip", "插入当前执行（补充/修正）"))}">${ICONS.inject}<span>${escapeHtml(tr("ai.queueInject", "插入当前"))}</span></button>
            <button type="button" class="ai-q-btn" data-q-act="edit" title="${escapeHtml(tr("ai.queueEdit", "撤回编辑"))}">${ICONS.edit}</button>
            <button type="button" class="ai-q-btn is-del" data-q-act="del" title="${escapeHtml(tr("ai.queueDel", "删除指令"))}">${ICONS.trash}</button>
          </div>
        `;
        row.querySelector('[data-q-act="up"]')?.addEventListener("click", () => this._moveQueued(idx, idx - 1));
        row.querySelector('[data-q-act="down"]')?.addEventListener("click", () => this._moveQueued(idx, idx + 1));
        row.querySelector('[data-q-act="inject"]')?.addEventListener("click", () => this._injectQueued(qItem.id));
        row.querySelector('[data-q-act="edit"]')?.addEventListener("click", () => this._recallQueued(qItem.id));
        row.querySelector('[data-q-act="del"]')?.addEventListener("click", () => this._removeQueued(qItem.id));
        listEl.appendChild(row);
      });
    },

    _enqueueCommand(text, opts = {}) {
      const q = (s) => this.panel.querySelector(s);
      this.queuedCommands.push({
        id: `q_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`,
        text,
        model: opts.model || q("#ai-model-select").value,
        permissionMode: opts.permissionMode || q("#ai-perm-select").value,
        createdAt: Date.now(),
      });
      this.queueCollapsed = false;
      this._renderQueuePanel();
    },

    _moveQueued(fromIdx, toIdx) {
      if (fromIdx < 0 || toIdx < 0 || fromIdx >= this.queuedCommands.length || toIdx >= this.queuedCommands.length || fromIdx === toIdx) return;
      const [moved] = this.queuedCommands.splice(fromIdx, 1);
      this.queuedCommands.splice(toIdx, 0, moved);
      this._renderQueuePanel();
    },

    _removeQueued(queueId) {
      this.queuedCommands = this.queuedCommands.filter((it) => it.id !== queueId);
      this._renderQueuePanel();
    },

    _recallQueued(queueId) {
      const idx = this.queuedCommands.findIndex((it) => it.id === queueId);
      if (idx === -1) return;
      const [item] = this.queuedCommands.splice(idx, 1);
      this._renderQueuePanel();
      const inp = this.panel.querySelector("#ai-prompt-input");
      const cur = inp.value.trim();
      inp.value = cur ? `${item.text}\n${cur}` : item.text;
      inp.focus();
      inp.setSelectionRange(inp.value.length, inp.value.length);
    },

    async _injectQueued(queueId) {
      const idx = this.queuedCommands.findIndex((it) => it.id === queueId);
      if (idx === -1) return;
      const [qItem] = this.queuedCommands.splice(idx, 1);
      this._renderQueuePanel();

      const activeItem = this.items.find((it) => it.id === this.activeItemId && it.status === "working");
      if (!activeItem || !this.activeRunId) {
        this._sendMessage(qItem.text, { model: qItem.model, permissionMode: qItem.permissionMode });
        return;
      }

      if (!Array.isArray(activeItem.steers)) activeItem.steers = [];
      const steerEntry = { text: qItem.text, status: "sending", ts: Date.now() };
      activeItem.steers.push(steerEntry);
      activeItem.collapsed = false;
      this._patchItemInLog(activeItem, true);
      this._renderHistorySidebar(false);

      try {
        const res = await this._apiJson(`/api/ai/runs/${encodeURIComponent(this.activeRunId)}/steer`, "POST", { text: qItem.text });
        if (res.injected) {
          steerEntry.status = "injected";
          await aiDb.putItem(activeItem);
          this._patchItemInLog(activeItem, true);
          this._renderHistorySidebar(false);
        } else {
          // 原任务恰好已结束，撤销挂在旧卡上的子项并作为新指令立即执行
          activeItem.steers = activeItem.steers.filter((s) => s !== steerEntry);
          this._patchItemInLog(activeItem, false);
          this._submitOrQueue(qItem.text, { model: qItem.model, permissionMode: qItem.permissionMode });
        }
      } catch (err) {
        steerEntry.status = "failed";
        this._patchItemInLog(activeItem, false);
        this.bridge.notice?.(err.message || "插入指令失败", "err");
      }
    },

    _flushNextQueue() {
      if (this.running || !this.queuedCommands.length) return;
      setTimeout(() => {
        if (this.running || !this.queuedCommands.length) return;
        const next = this.queuedCommands.shift();
        this._renderQueuePanel();
        if (next) this._sendMessage(next.text, { model: next.model, permissionMode: next.permissionMode });
      }, 120);
    },

    /* ==================== 发送、流式执行与审批 ==================== */
    _handleSendInput() {
      const inp = this.panel.querySelector("#ai-prompt-input");
      if (!inp) return;
      const text = inp.value.trim();
      if (!text) return;
      inp.value = "";
      this.inputHistIndex = -1;
      this._submitOrQueue(text);
    },

    _submitOrQueue(text, opts = {}) {
      if (this.config && !this.config.has_api_key) {
        this._toggleConfigDrawer(true);
        this._setConfigFeedback(tr("ai.needKeyHint", "请先配置 DeepSeek API Key"), true);
        return;
      }
      if (this.running) {
        this._enqueueCommand(text, opts);
        return;
      }
      this._sendMessage(text, opts);
    },

    _setRunning(isRunning) {
      this.running = isRunning;
      const q = (sel) => this.panel.querySelector(sel);
      q("#ai-stop-btn").hidden = !isRunning;
      q("#ai-status-dot").classList.toggle("is-busy", isRunning);
      this._updateTabBadges();
    },

    async _stopActiveRun() {
      const runId = this.activeRunId;
      if (this.abortController) {
        try { this.abortController.abort(); } catch {}
      }
      if (runId) {
        this._apiJson(`/api/ai/runs/${encodeURIComponent(runId)}/cancel`, "POST", {}).catch(() => {});
      }
    },

    async _sendMessage(text, opts = {}) {
      const q = (sel) => this.panel.querySelector(sel);
      const ctx = this.bridge.getContext ? this.bridge.getContext() : {};
      const model = opts.model || q("#ai-model-select").value;
      const permissionMode = opts.permissionMode || q("#ai-perm-select").value;
      const maxSteps = Number(q("#ai-cfg-maxsteps").value || 8);
      const temperature = Number(q("#ai-cfg-temp").value || 0.2);

      // 发送时若在纯结果页，切到日志页看实时过程（分屏态保持分屏）
      if (this.activeTab === "result") this._switchTab("log");

      const item = {
        id: `it_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`,
        runId: null,
        prompt: text,
        steers: [],
        status: "working",
        model,
        permissionMode,
        logs: [{ time: formatClock(Date.now()), text: tr("ai.logSubmitted", "指令已提交至 Harness") }],
        reasoning: "",
        tools: [],
        answer: "",
        errorText: "",
        context: { workspace: ctx.workspace || "", database: ctx.database || "", table: ctx.table || "" },
        usage: {},
        durationMs: 0,
        collapsed: false,
        createdAt: Date.now(),
      };

      this.items.push(item);
      this.activeItemId = item.id;
      this.selectedItemId = item.id;
      await aiDb.putItem(item);
      this._renderLogFeed(true);
      this._renderHistorySidebar(false);

      this._setRunning(true);
      this.activeRunId = null;
      this.abortController = new AbortController();
      const metricsEl = q("#ai-run-metrics");

      const handleEvent = (eventName, data) => {
        if (eventName === "meta") {
          this.activeRunId = data.run_id || null;
          item.runId = data.run_id || null;
          if (data.session_id) this.sessionId = data.session_id;
          metricsEl.textContent = `${data.model} · ${data.permission_mode}`;
          return;
        }
        if (eventName === "status") {
          if (data.message) {
            item.logs.push({ time: formatClock(Date.now()), text: data.message });
            this._patchItemInLog(item, true);
          }
          return;
        }
        if (eventName === "steer_injected") {
          const injectedList = data.steers || [];
          for (const st of item.steers) {
            if (injectedList.includes(st.text)) st.status = "injected";
          }
          this._patchItemInLog(item, true);
          this._renderHistorySidebar(false);
          return;
        }
        if (eventName === "reasoning") {
          item.reasoning += data.delta || "";
          this._patchItemInLog(item, true);
          return;
        }
        if (eventName === "delta") {
          item.answer += data.delta || "";
          this._patchItemInLog(item, true);
          if (this.activeTab === "split" && this.selectedItemId === item.id) {
            this._renderResultPane(item);
          }
          return;
        }
        if (eventName === "tool_start") {
          item.tools.push({
            callId: data.call_id,
            tool: data.tool,
            riskLevel: data.risk_level,
            summary: data.summary,
            arguments: data.arguments,
            state: "running",
            isError: false,
            durationMs: 0,
            preview: "",
          });
          item.logs.push({ time: formatClock(Date.now()), text: data.summary || `调用 ${data.tool}` });
          this._patchItemInLog(item, true);
          return;
        }
        if (eventName === "tool_result") {
          const tl = item.tools.find((t) => t.callId === data.call_id);
          if (tl) {
            tl.state = "done";
            tl.isError = Boolean(data.is_error);
            tl.durationMs = data.duration_ms || 0;
            tl.preview = data.preview || "";
          }
          this._patchItemInLog(item, true);
          return;
        }
        if (eventName === "approval_required") {
          const assistEl = this.panel.querySelector(`.ai-msg-assistant[data-item-id="${item.id}"]`);
          const host = assistEl?.querySelector(".ai-approvals-host");
          if (!host) return;
          const isHigh = data.risk_level === "high_risk";
          const targetTxt = [data.target?.workspace, data.target?.database, data.target?.table].filter(Boolean).join(" / ");
          const card = document.createElement("div");
          card.className = `ai-approval-card ${isHigh ? "is-high-risk" : "is-write-risk"}`;
          card.dataset.approvalId = data.approval_id;
          card.innerHTML = `
            <div class="ai-approval-head">
              <span class="ai-approval-title">${ICONS.shield}<strong>${escapeHtml(isHigh ? tr("ai.approvalHighTitle", "高危写操作审批") : tr("ai.approvalWriteTitle", "写操作审批"))}</strong></span>
              <code>${escapeHtml(data.tool || "")}</code>
            </div>
            <div class="ai-approval-summary">${escapeHtml(data.summary || "")}</div>
            ${targetTxt ? `<div class="ai-approval-target">${escapeHtml(targetTxt)}</div>` : ""}
            <pre class="ai-approval-args">${escapeHtml(JSON.stringify(data.arguments || {}, null, 2))}</pre>
            <div class="ai-approval-controls">
              <input type="text" class="ai-approval-reason" placeholder="${escapeHtml(tr("ai.approvalReasonPh", "拒绝原因（可选）"))}">
              <div class="button-row">
                <button type="button" class="secondary small" data-ai-approval-decision="reject">${escapeHtml(tr("ai.reject", "拒绝"))}</button>
                <button type="button" class="${isHigh ? "danger" : ""} small" data-ai-approval-decision="approve">${escapeHtml(tr("ai.approve", "批准执行"))}</button>
              </div>
            </div>
          `;
          host.appendChild(card);
          card.querySelector('[data-ai-approval-decision="reject"]')?.focus();
          this._scrollToBottom();
          return;
        }
        if (eventName === "approval_resolved") {
          const card = this.panel.querySelector(`[data-approval-id="${data.approval_id}"]`);
          if (card) {
            card.dataset.resolved = "1";
            card.classList.add(data.decision === "approve" ? "is-approved" : "is-rejected");
            const ctrl = card.querySelector(".ai-approval-controls");
            if (ctrl) {
              ctrl.innerHTML = `<span class="ai-approval-result">${escapeHtml(
                data.decision === "approve"
                  ? tr("ai.approvedLabel", "已批准执行")
                  : `${tr("ai.rejectedLabel", "已拒绝")}${data.reason ? `：${data.reason}` : ""}`
              )}</span>`;
            }
          }
          return;
        }
        if (eventName === "ui_refresh") {
          this.bridge.refreshUi?.(data.scope, data);
          return;
        }
        if (eventName === "error") {
          item.status = "error";
          item.errorText = data.error || "执行失败";
          item.collapsed = true;
          this._patchItemInLog(item, true);
          return;
        }
        if (eventName === "done") {
          item.status = data.cancelled ? "cancelled" : (item.status === "error" ? "error" : "done");
          item.collapsed = true;
          item.usage = data.usage || {};
          item.durationMs = data.duration_ms || 0;
          if (item.status === "done") {
            item.steers.forEach((s) => { if (s.status !== "failed") s.status = "done"; });
          }
          const totalTok = item.usage.total_tokens || 0;
          metricsEl.textContent = `${data.model} · ${data.tool_calls || 0} calls · ${totalTok ? `${totalTok} tok · ` : ""}${item.durationMs}ms`;
          this._patchItemInLog(item, true);
        }
      };

      try {
        const response = await fetch("/api/ai/chat", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Accept: "text/event-stream",
            "X-AI-Client-Id": this.clientId,
          },
          body: JSON.stringify({
            client_id: this.clientId,
            session_id: this.sessionId,
            message: text,
            model,
            permission_mode: permissionMode,
            max_steps: maxSteps,
            temperature,
            context: ctx,
          }),
          signal: this.abortController.signal,
        });
        if (!response.ok) {
          const errData = await response.json().catch(() => ({}));
          throw new Error(errData.error || `HTTP ${response.status}`);
        }

        const reader = response.body.getReader();
        const decoder = new TextDecoder("utf-8");
        let buffer = "";
        while (true) {
          const { value, done } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          const frames = buffer.split("\n\n");
          buffer = frames.pop() || "";
          for (const frame of frames) {
            let evName = "message";
            const dataLines = [];
            for (const rawLine of frame.split("\n")) {
              const line = rawLine.trimEnd();
              if (!line || line.startsWith(":")) continue;
              if (line.startsWith("event:")) evName = line.slice(6).trim();
              else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
            }
            if (!dataLines.length) continue;
            try { handleEvent(evName, JSON.parse(dataLines.join("\n"))); } catch {}
          }
        }
      } catch (err) {
        if (err.name === "AbortError") {
          item.status = "cancelled";
          item.errorText = tr("ai.aborted", "已中止生成");
        } else {
          item.status = "error";
          item.errorText = err.message || "请求异常";
        }
        item.collapsed = true;
      } finally {
        if (item.status === "working") item.status = "done";
        await aiDb.putItem(item);
        this.activeRunId = null;
        this.activeItemId = null;
        this.abortController = null;
        this._setRunning(false);
        this._patchItemInLog(item, true);
        this._renderHistorySidebar(false);
        if (item.status === "done" && item.answer) {
          this._openItemInResult(item, this.activeTab !== "split");
        }
        this._flushNextQueue();
      }
    },

    async _submitApproval(card, approvalId, decision, reason) {
      card.querySelectorAll("button").forEach((b) => { b.disabled = true; });
      try {
        await this._apiJson(`/api/ai/approvals/${encodeURIComponent(approvalId)}`, "POST", { decision, reason });
      } catch (err) {
        card.querySelectorAll("button").forEach((b) => { b.disabled = false; });
        this.bridge.notice?.(err.message || "审批提交失败", "err");
      }
    },

    /* ==================== 窗口位置/多边缩放/侧栏与分屏拖拽 ==================== */
    _saveBounds() {
      if (!this.panel || this.maximized) return;
      const rect = this.panel.getBoundingClientRect();
      if (rect.width < 420 || rect.height < 360) return;
      try {
        localStorage.setItem(WIN_STORAGE_KEY, JSON.stringify({
          left: Math.round(rect.left),
          top: Math.round(rect.top),
          width: Math.round(rect.width),
          height: Math.round(rect.height),
        }));
      } catch {}
    },

    _restoreBounds() {
      if (!this.panel) return;
      const maxW = Math.max(480, window.innerWidth - 24);
      const maxH = Math.max(420, window.innerHeight - 24);
      let w = Math.min(880, maxW);
      let h = Math.min(640, maxH);
      let l = Math.max(12, window.innerWidth - w - 18);
      let t = Math.max(46, window.innerHeight - h - 18);
      try {
        const saved = JSON.parse(localStorage.getItem(WIN_STORAGE_KEY) || "null");
        if (saved) {
          w = Math.max(480, Math.min(maxW, Number(saved.width) || w));
          h = Math.max(420, Math.min(maxH, Number(saved.height) || h));
          l = Math.max(8, Math.min(window.innerWidth - w - 8, Number(saved.left) || l));
          t = Math.max(8, Math.min(window.innerHeight - h - 8, Number(saved.top) || t));
        }
      } catch {}
      this.panel.style.left = `${l}px`;
      this.panel.style.top = `${t}px`;
      this.panel.style.right = "auto";
      this.panel.style.bottom = "auto";
      this.panel.style.width = `${w}px`;
      this.panel.style.height = `${h}px`;
    },

    _bindDragAndResize() {
      const q = (s) => this.panel.querySelector(s);

      // 1) 标题栏拖动窗口
      const handle = q("#ai-win-drag-handle");
      handle.addEventListener("mousedown", (e) => {
        if (this.maximized || e.button !== 0 || e.target.closest("button, select, input")) return;
        const rect = this.panel.getBoundingClientRect();
        const startX = e.clientX, startY = e.clientY;
        const origL = rect.left, origT = rect.top;
        document.body.classList.add("ai-is-dragging");
        const onMove = (ev) => {
          const nextL = Math.max(8, Math.min(window.innerWidth - 160, origL + (ev.clientX - startX)));
          const nextT = Math.max(8, Math.min(window.innerHeight - 60, origT + (ev.clientY - startY)));
          this.panel.style.left = `${nextL}px`;
          this.panel.style.top = `${nextT}px`;
        };
        const onUp = () => {
          document.body.classList.remove("ai-is-dragging");
          window.removeEventListener("mousemove", onMove);
          window.removeEventListener("mouseup", onUp);
          this._saveBounds();
        };
        window.addEventListener("mousemove", onMove);
        window.addEventListener("mouseup", onUp);
      });

      // 2) 多边 + 右下角调节窗口大小
      this.panel.querySelectorAll("[data-edge]").forEach((edgeEl) => {
        edgeEl.addEventListener("mousedown", (e) => {
          if (this.maximized || e.button !== 0) return;
          e.preventDefault();
          const edge = edgeEl.dataset.edge;
          const rect = this.panel.getBoundingClientRect();
          const startX = e.clientX, startY = e.clientY;
          document.body.classList.add("ai-is-dragging");

          const onMove = (ev) => {
            const dx = ev.clientX - startX;
            const dy = ev.clientY - startY;
            let l = rect.left, t = rect.top, w = rect.width, h = rect.height;
            if (edge.includes("e")) w = Math.max(480, Math.min(window.innerWidth - l - 8, rect.width + dx));
            if (edge.includes("s")) h = Math.max(400, Math.min(window.innerHeight - t - 8, rect.height + dy));
            if (edge.includes("w")) {
              const nextW = Math.max(480, Math.min(rect.right - 8, rect.width - dx));
              l = rect.right - nextW;
              w = nextW;
            }
            if (edge.includes("n")) {
              const nextH = Math.max(400, Math.min(rect.bottom - 8, rect.height - dy));
              t = rect.bottom - nextH;
              h = nextH;
            }
            this.panel.style.left = `${Math.round(l)}px`;
            this.panel.style.top = `${Math.round(t)}px`;
            this.panel.style.width = `${Math.round(w)}px`;
            this.panel.style.height = `${Math.round(h)}px`;
            this._updateSplitAvailability();
          };
          const onUp = () => {
            document.body.classList.remove("ai-is-dragging");
            window.removeEventListener("mousemove", onMove);
            window.removeEventListener("mouseup", onUp);
            this._saveBounds();
            this._syncSidebarIndicator(true);
          };
          window.addEventListener("mousemove", onMove);
          window.addEventListener("mouseup", onUp);
        });
      });

      // 3) 左侧历史栏拖拽调宽
      const sbResizer = q("#ai-sb-resizer");
      sbResizer.addEventListener("mousedown", (e) => {
        if (e.button !== 0) return;
        e.preventDefault();
        const startX = e.clientX, startW = this.sidebarWidth;
        sbResizer.classList.add("is-dragging");
        document.body.classList.add("ai-is-dragging");
        const onMove = (ev) => {
          this.sidebarWidth = Math.max(180, Math.min(380, Math.round(startW + (ev.clientX - startX))));
          this.panel.style.setProperty("--ai-sb-w", `${this.sidebarWidth}px`);
        };
        const onUp = () => {
          sbResizer.classList.remove("is-dragging");
          document.body.classList.remove("ai-is-dragging");
          localStorage.setItem(SB_WIDTH_KEY, String(this.sidebarWidth));
          window.removeEventListener("mousemove", onMove);
          window.removeEventListener("mouseup", onUp);
          this._syncSidebarIndicator(true);
        };
        window.addEventListener("mousemove", onMove);
        window.addEventListener("mouseup", onUp);
      });
      sbResizer.addEventListener("dblclick", () => {
        this.sidebarWidth = 236;
        localStorage.setItem(SB_WIDTH_KEY, "236");
        this.panel.style.setProperty("--ai-sb-w", "236px");
        this._syncSidebarIndicator(true);
      });

      // 4) 分屏比例拖拽条
      const splitResizer = q("#ai-split-resizer");
      const stageBody = q("#ai-stage-body");
      splitResizer.addEventListener("mousedown", (e) => {
        if (this.activeTab !== "split" || e.button !== 0) return;
        e.preventDefault();
        splitResizer.classList.add("is-dragging");
        document.body.classList.add("ai-is-dragging");
        const onMove = (ev) => {
          const rect = stageBody.getBoundingClientRect();
          if (rect.width <= 0) return;
          this.splitLogPct = Math.max(25, Math.min(72, ((ev.clientX - rect.left) / rect.width) * 100));
          this.panel.style.setProperty("--ai-split-log-w", `${this.splitLogPct.toFixed(1)}%`);
        };
        const onUp = () => {
          splitResizer.classList.remove("is-dragging");
          document.body.classList.remove("ai-is-dragging");
          localStorage.setItem(SPLIT_W_KEY, this.splitLogPct.toFixed(1));
          window.removeEventListener("mousemove", onMove);
          window.removeEventListener("mouseup", onUp);
        };
        window.addEventListener("mousemove", onMove);
        window.addEventListener("mouseup", onUp);
      });
      splitResizer.addEventListener("dblclick", () => {
        this.splitLogPct = 44;
        localStorage.setItem(SPLIT_W_KEY, "44");
        this.panel.style.setProperty("--ai-split-log-w", "44%");
      });
    },
  };

  window.rtdbAiAssistant = controller;
})();
