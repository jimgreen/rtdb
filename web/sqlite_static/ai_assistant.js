/* RTDB 实用化 AI 助手弹窗（基于 DeepSeek + Agent Harness）
 * 特性：
 * - 非阻塞可拖拽、可缩放浮动工程弹窗（全 14 套主题自洽 + zh-CN / en-US / ru-RU 三语）
 * - SSE 流式渲染（正文 Markdown、R1 推理折叠块、工具调用时间线、HITL 写/高危审批卡）
 * - 与主界面深度双向联动：自动感知当前工作区/库/表、SQL 一键填入/执行、写后自动刷新主表
 */
(function () {
  const POS_STORAGE_KEY = "rtdb.ai.window.v1";

  const ICONS = {
    spark: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3l1.9 5.3L19 10l-5.1 1.7L12 17l-1.9-5.3L5 10l5.1-1.7L12 3z"/><path d="M19 15l.8 2.2L22 18l-2.2.8L19 21l-.8-2.2L16 18l2.2-.8L19 15z"/></svg>',
    plus: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg>',
    settings: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9c.26.6.85 1 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg>',
    max: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><rect x="4" y="4" width="16" height="16" rx="2"/></svg>',
    close: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>',
    send: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><line x1="22" y1="2" x2="11" y2="13"/><polygon points="22 2 15 22 11 13 2 9 22 2"/></svg>',
    stop: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><rect x="6" y="6" width="12" height="12" rx="2"/></svg>',
    play: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><polygon points="6 4 20 12 6 20 6 4"/></svg>',
    copy: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>',
    arrowIn: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><polyline points="9 10 4 15 9 20"/><path d="M20 4v7a4 4 0 0 1-4 4H4"/></svg>',
    shield: '<svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>',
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

  function formatInlineMarkdown(raw) {
    let s = escapeHtml(raw);
    s = s.replace(/`([^`\n]+)`/g, '<code class="ai-inline-code">$1</code>');
    s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    s = s.replace(/\*([^*\n]+)\*/g, "<em>$1</em>");
    return s;
  }

  /** 将安全转义后的 Markdown 转为高可读 HTML，并为 ```sql 代码块自动挂载操作栏 */
  function renderMarkdown(source, sqlBlocksOut) {
    const text = String(source || "").replace(/\r\n/g, "\n");
    if (!text.trim()) return "";
    const parts = [];
    const fenceRe = /```([a-zA-Z0-9_-]*)\n([\s\S]*?)```/g;
    let lastIndex = 0;
    let match;
    while ((match = fenceRe.exec(text)) !== null) {
      if (match.index > lastIndex) {
        parts.push({ type: "text", content: text.slice(lastIndex, match.index) });
      }
      parts.push({ type: "code", lang: (match[1] || "").toLowerCase(), content: match[2].replace(/\n$/, "") });
      lastIndex = fenceRe.lastIndex;
    }
    if (lastIndex < text.length) {
      parts.push({ type: "text", content: text.slice(lastIndex) });
    }

    const htmlChunks = [];
    for (const part of parts) {
      if (part.type === "code") {
        const idx = sqlBlocksOut.length;
        const isSql = part.lang === "sql" || (!part.lang && /^\s*(SELECT|WITH|INSERT|UPDATE|DELETE|EXPLAIN)\b/i.test(part.content));
        sqlBlocksOut.push({ code: part.content, isSql });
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
        if (!line.trim()) { i += 1; continue; }

        // Markdown 表格
        if (line.includes("|") && i + 1 < lines.length && /^\s*\|?[\s:-]+\|[\s|:-]*$/.test(lines[i + 1])) {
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

        // 标题
        const hMatch = line.match(/^(#{1,4})\s+(.+)$/);
        if (hMatch) {
          const level = Math.min(4, hMatch[1].length + 2);
          htmlChunks.push(`<h${level} class="ai-md-h">${formatInlineMarkdown(hMatch[2])}</h${level}>`);
          i += 1;
          continue;
        }

        // 无序 / 有序列表
        if (/^\s*[-*]\s+/.test(line)) {
          const items = [];
          while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
            items.push(`<li>${formatInlineMarkdown(lines[i].replace(/^\s*[-*]\s+/, ""))}</li>`);
            i += 1;
          }
          htmlChunks.push(`<ul class="ai-md-list">${items.join("")}</ul>`);
          continue;
        }
        if (/^\s*\d+\.\s+/.test(line)) {
          const items = [];
          while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
            items.push(`<li>${formatInlineMarkdown(lines[i].replace(/^\s*\d+\.\s+/, ""))}</li>`);
            i += 1;
          }
          htmlChunks.push(`<ol class="ai-md-list">${items.join("")}</ol>`);
          continue;
        }

        // 普通段落
        const para = [];
        while (
          i < lines.length
          && lines[i].trim()
          && !/^(#{1,4})\s+/.test(lines[i])
          && !/^\s*[-*]\s+/.test(lines[i])
          && !/^\s*\d+\.\s+/.test(lines[i])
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

  async function apiJson(url, method = "GET", body = null) {
    const opts = { method, headers: {} };
    if (body !== null) {
      opts.headers["Content-Type"] = "application/json";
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
  }

  const controller = {
    bridge: null,
    root: null,
    panel: null,
    open: false,
    maximized: false,
    configOpen: false,
    config: null,
    sessionId: null,
    activeRunId: null,
    abortController: null,
    running: false,
    contextTimer: null,
    sqlBlockStore: new Map(),

    init(bridge) {
      this.bridge = bridge || {};
      this.root = document.getElementById("ai-assistant-root");
      if (!this.root) return;
      this._buildDom();
      this._restoreBounds();
      this._bindTopbarButton();
      this._bindDragAndResize();
      this._refreshConfig();
      if (window.rtdbI18n && typeof window.rtdbI18n.onChange === "function") {
        window.rtdbI18n.onChange(() => this._syncLabels());
      }
    },

    _bindTopbarButton() {
      const btn = document.getElementById("open-ai-assistant");
      if (btn) {
        btn.addEventListener("click", () => this.toggle());
      }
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
      const btn = document.getElementById("open-ai-assistant");
      if (btn) btn.setAttribute("aria-pressed", "true");
      this._syncContextBar();
      this._refreshConfig();
      if (!this.contextTimer) {
        this.contextTimer = setInterval(() => {
          if (this.open) this._syncContextBar();
        }, 1500);
      }
      requestAnimationFrame(() => {
        const input = this.panel.querySelector("#ai-prompt-input");
        if (input) input.focus();
      });
    },

    hide() {
      if (!this.panel) return;
      this.open = false;
      this.panel.hidden = true;
      const btn = document.getElementById("open-ai-assistant");
      if (btn) btn.setAttribute("aria-pressed", "false");
    },

    _buildDom() {
      this.root.innerHTML = `
        <section id="ai-assistant-dialog" class="ai-window" role="dialog" aria-label="AI 助手" hidden>
          <header class="ai-win-head" id="ai-win-drag-handle">
            <div class="ai-win-title-group">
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
              <button type="button" id="ai-new-session" class="ghost ai-head-btn" title="新建会话" aria-label="新建会话" data-i18n-title="ai.newSession" data-i18n-aria-label="ai.newSession">${ICONS.plus}</button>
              <button type="button" id="ai-toggle-config" class="ghost ai-head-btn" title="DeepSeek 与 Harness 配置" aria-label="配置" data-i18n-title="ai.configTitle" data-i18n-aria-label="ai.configTitle">${ICONS.settings}</button>
              <button type="button" id="ai-toggle-max" class="ghost ai-head-btn" title="最大化 / 还原" aria-label="最大化" data-i18n-title="ai.maximize" data-i18n-aria-label="ai.maximize">${ICONS.max}</button>
              <button type="button" id="ai-close-btn" class="ghost ai-head-btn" title="关闭 (Esc)" aria-label="关闭" data-i18n-title="ai.close" data-i18n-aria-label="ai.close">${ICONS.close}</button>
            </div>
          </header>

          <div class="ai-context-strip">
            <span id="ai-context-pill" class="ai-context-pill">—</span>
            <button type="button" id="ai-key-status-btn" class="ai-key-badge" title="点击配置 DeepSeek API Key">—</button>
          </div>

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

          <div id="ai-messages" class="ai-messages" aria-live="polite"></div>

          <div class="ai-quick-bar" id="ai-quick-bar"></div>

          <footer class="ai-composer">
            <textarea id="ai-prompt-input" rows="2" placeholder="输入问题或操作指令（Enter 发送 · Shift+Enter 换行）" data-i18n-placeholder="ai.inputPlaceholder"></textarea>
            <div class="ai-composer-bar">
              <span id="ai-run-metrics" class="ai-run-metrics">Harness · 25 Tools</span>
              <div class="button-row">
                <button type="button" id="ai-stop-btn" class="danger-outline small" hidden>${ICONS.stop}<span data-i18n="ai.stop">停止</span></button>
                <button type="button" id="ai-send-btn" class="small">${ICONS.send}<span data-i18n="ai.send">发送</span></button>
              </div>
            </div>
          </footer>
          <div class="ai-resize-handle" id="ai-resize-handle" aria-hidden="true"></div>
        </section>
      `;

      this.panel = this.root.querySelector("#ai-assistant-dialog");
      this._renderQuickChips();
      this._renderEmptyWelcome();
      this._bindInternalEvents();
      this._syncLabels();
    },

    _quickPrompts() {
      return [
        {
          id: "inspect_table",
          label: tr("ai.quickInspectTable", "当前表体检"),
          prompt: tr(
            "ai.quickInspectTablePrompt",
            "请对当前数据表执行完整性校验、抽样查看前 10 条数据，总结字段分布、空值或潜在异常。"
          ),
        },
        {
          id: "anomaly",
          label: tr("ai.quickAnomaly", "异常值筛查"),
          prompt: tr(
            "ai.quickAnomalyPrompt",
            "请结合当前表结构，编写并执行只读 SQL 筛查关键数值列的极值、异常值或空值，并给出可复用的查询 SQL。"
          ),
        },
        {
          id: "explain_sql",
          label: tr("ai.quickExplain", "SQL 诊断"),
          prompt: tr(
            "ai.quickExplainPrompt",
            "请分析当前 SQL 输入框（或针对当前表的主键/常用筛选项）的执行计划，判断是否走索引并给出优化建议。"
          ),
        },
        {
          id: "db_overview",
          label: tr("ai.quickDbOverview", "全库巡检"),
          prompt: tr(
            "ai.quickDbOverviewPrompt",
            "请列出当前数据库的所有表及记录数，并对运维状态和近期错误日志做一次简要体检。"
          ),
        },
        {
          id: "audit_logs",
          label: tr("ai.quickLogs", "变更复盘"),
          prompt: tr(
            "ai.quickLogsPrompt",
            "请查询当前库最近 20 条审计日志，重点汇总写操作、结构变更与失败记录。"
          ),
        },
      ];
    },

    _renderQuickChips() {
      const bar = this.panel.querySelector("#ai-quick-bar");
      if (!bar) return;
      const chips = this._quickPrompts();
      bar.innerHTML = chips
        .map((c) => `<button type="button" class="ai-chip" data-ai-quick="${c.id}">${escapeHtml(c.label)}</button>`)
        .join("");
      bar.querySelectorAll(".ai-chip").forEach((btn) => {
        btn.addEventListener("click", () => {
          const item = chips.find((c) => c.id === btn.dataset.aiQuick);
          if (!item || this.running) return;
          this._sendMessage(item.prompt);
        });
      });
    },

    _renderEmptyWelcome() {
      const list = this.panel.querySelector("#ai-messages");
      if (!list) return;
      list.innerHTML = `
        <div class="ai-empty-state">
          <div class="ai-empty-icon">${ICONS.spark}</div>
          <div class="ai-empty-title">${escapeHtml(tr("ai.emptyTitle", "DeepSeek · RTDB Agent Harness"))}</div>
          <div class="ai-empty-tags">
            <span>25 MCP Tools</span>
            <span>${escapeHtml(tr("ai.tagSqlLink", "SQL 联动执行"))}</span>
            <span>${escapeHtml(tr("ai.tagHitl", "高危写审批"))}</span>
          </div>
        </div>
      `;
    },

    _bindInternalEvents() {
      const q = (sel) => this.panel.querySelector(sel);

      q("#ai-close-btn").addEventListener("click", () => this.hide());
      q("#ai-toggle-max").addEventListener("click", () => {
        this.maximized = !this.maximized;
        this.panel.classList.toggle("is-maximized", this.maximized);
      });
      q("#ai-toggle-config").addEventListener("click", () => this._toggleConfigDrawer());
      q("#ai-key-status-btn").addEventListener("click", () => this._toggleConfigDrawer(true));
      q("#ai-new-session").addEventListener("click", () => this._resetSession());
      q("#ai-send-btn").addEventListener("click", () => this._handleSendInput());
      q("#ai-stop-btn").addEventListener("click", () => this._stopActiveRun());

      q("#ai-prompt-input").addEventListener("keydown", (event) => {
        if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
          event.preventDefault();
          this._handleSendInput();
        }
      });

      q("#ai-model-select").addEventListener("change", () => {
        const model = q("#ai-model-select").value;
        apiJson("/api/ai/config", "PUT", { model }).then((cfg) => {
          this.config = cfg;
        }).catch(() => {});
      });

      q("#ai-perm-select").addEventListener("change", () => {
        const permission_mode = q("#ai-perm-select").value;
        apiJson("/api/ai/config", "PUT", { permission_mode }).then((cfg) => {
          this.config = cfg;
        }).catch(() => {});
      });

      q("#ai-cfg-save").addEventListener("click", () => this._saveConfig());
      q("#ai-cfg-test").addEventListener("click", () => this._testConfig());
      q("#ai-cfg-clear-key").addEventListener("click", () => this._clearApiKey());

      // 委托处理消息流内的 SQL 动作按钮、复制按钮与审批按钮
      q("#ai-messages").addEventListener("click", (event) => {
        const copyBtn = event.target.closest("[data-ai-code-copy]");
        if (copyBtn) {
          const msgEl = copyBtn.closest("[data-msg-id]");
          const entry = this._lookupCodeBlock(msgEl?.dataset.msgId, Number(copyBtn.dataset.aiCodeCopy));
          if (entry && navigator.clipboard) {
            navigator.clipboard.writeText(entry.code).then(() => {
              this.bridge.notice?.(tr("ai.copiedCode", "已复制代码"), "ok");
            }).catch(() => {});
          }
          return;
        }
        const fillBtn = event.target.closest("[data-ai-sql-fill]");
        if (fillBtn) {
          const msgEl = fillBtn.closest("[data-msg-id]");
          const entry = this._lookupCodeBlock(msgEl?.dataset.msgId, Number(fillBtn.dataset.aiSqlFill));
          if (entry && this.bridge.fillSql) {
            this.bridge.fillSql(entry.code, { runNow: false });
          }
          return;
        }
        const runBtn = event.target.closest("[data-ai-sql-run]");
        if (runBtn) {
          const msgEl = runBtn.closest("[data-msg-id]");
          const entry = this._lookupCodeBlock(msgEl?.dataset.msgId, Number(runBtn.dataset.aiSqlRun));
          if (entry && this.bridge.fillSql) {
            this.bridge.fillSql(entry.code, { runNow: true });
          }
          return;
        }
        const approveBtn = event.target.closest("[data-ai-approval-decision]");
        if (approveBtn) {
          const card = approveBtn.closest("[data-approval-id]");
          if (!card || card.dataset.resolved === "1") return;
          const approvalId = card.dataset.approvalId;
          const decision = approveBtn.dataset.aiApprovalDecision;
          const reasonInput = card.querySelector(".ai-approval-reason");
          const reason = reasonInput ? reasonInput.value.trim() : "";
          this._submitApproval(card, approvalId, decision, reason);
        }
      });

      document.addEventListener("keydown", (event) => {
        if ((event.ctrlKey || event.metaKey) && event.shiftKey && event.key.toLowerCase() === "a") {
          event.preventDefault();
          this.toggle();
          return;
        }
        if (event.key === "Escape" && this.open) {
          const active = document.activeElement;
          if (active && this.panel.contains(active)) {
            this.hide();
          }
        }
      });
    },

    _lookupCodeBlock(msgId, idx) {
      const arr = this.sqlBlockStore.get(msgId);
      return arr && arr[idx] ? arr[idx] : null;
    },

    _toggleConfigDrawer(force) {
      const drawer = this.panel.querySelector("#ai-config-drawer");
      if (!drawer) return;
      this.configOpen = typeof force === "boolean" ? force : !this.configOpen;
      drawer.hidden = !this.configOpen;
      this.panel.querySelector("#ai-toggle-config")?.classList.toggle("is-active", this.configOpen);
      if (this.configOpen) {
        this._refreshConfig();
      }
    },

    async _refreshConfig() {
      try {
        const cfg = await apiJson("/api/ai/config");
        this.config = cfg;
        this._applyConfigToUi(cfg);
      } catch (err) {
        this._setConfigFeedback(err.message || "加载配置失败", true);
      }
    },

    _applyConfigToUi(cfg) {
      if (!cfg || !this.panel) return;
      const q = (sel) => this.panel.querySelector(sel);
      const modelSel = q("#ai-model-select");
      if (modelSel) {
        if (!Array.from(modelSel.options).some((o) => o.value === cfg.model)) {
          const opt = document.createElement("option");
          opt.value = cfg.model;
          opt.textContent = cfg.model;
          modelSel.appendChild(opt);
        }
        modelSel.value = cfg.model;
      }
      const permSel = q("#ai-perm-select");
      if (permSel) {
        permSel.value = cfg.server_mcp_readonly ? "readonly" : (cfg.permission_mode || "supervised");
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
      if (baseInput && document.activeElement !== baseInput) {
        baseInput.value = cfg.base_url || "https://api.deepseek.com";
      }
      const stepsSel = q("#ai-cfg-maxsteps");
      if (stepsSel) stepsSel.value = String(cfg.max_steps || 8);
      const tempSel = q("#ai-cfg-temp");
      if (tempSel) tempSel.value = String(cfg.temperature ?? 0.2);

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
        metrics.textContent = `Harness · ${cfg.tools_count || 25} Tools`;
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
        const cfg = await apiJson("/api/ai/config", "PUT", payload);
        this.config = cfg;
        this._applyConfigToUi(cfg);
        this._setConfigFeedback(tr("ai.cfgSaved", "配置已保存"), false);
      } catch (err) {
        this._setConfigFeedback(err.message || "保存失败", true);
      }
    },

    async _clearApiKey() {
      try {
        const cfg = await apiJson("/api/ai/config", "PUT", { clear_api_key: true });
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
        const res = await apiJson("/api/ai/test", "POST", payload);
        this._setConfigFeedback(
          tr("ai.cfgTestOk", "连通成功 · {ms} ms ({model})", { ms: res.latency_ms, model: res.model }),
          false
        );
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
      if (this.config) this._applyConfigToUi(this.config);
    },

    async _resetSession() {
      if (this.running) await this._stopActiveRun();
      if (this.sessionId) {
        apiJson(`/api/ai/sessions/${encodeURIComponent(this.sessionId)}`, "DELETE").catch(() => {});
      }
      this.sessionId = null;
      this.sqlBlockStore.clear();
      this._renderEmptyWelcome();
      this.panel.querySelector("#ai-run-metrics").textContent = `Harness · ${this.config?.tools_count || 25} Tools`;
    },

    _handleSendInput() {
      const input = this.panel.querySelector("#ai-prompt-input");
      if (!input || this.running) return;
      const text = input.value.trim();
      if (!text) return;
      input.value = "";
      this._sendMessage(text);
    },

    _setRunning(isRunning) {
      this.running = isRunning;
      const q = (sel) => this.panel.querySelector(sel);
      q("#ai-send-btn").hidden = isRunning;
      q("#ai-stop-btn").hidden = !isRunning;
      q("#ai-status-dot").classList.toggle("is-busy", isRunning);
      q("#ai-prompt-input").disabled = isRunning;
    },

    async _stopActiveRun() {
      const runId = this.activeRunId;
      if (this.abortController) {
        try { this.abortController.abort(); } catch {}
      }
      if (runId) {
        apiJson(`/api/ai/runs/${encodeURIComponent(runId)}/cancel`, "POST", {}).catch(() => {});
      }
    },

    _scrollToBottom() {
      const box = this.panel?.querySelector("#ai-messages");
      if (box) box.scrollTop = box.scrollHeight;
    },

    async _sendMessage(text) {
      if (this.config && !this.config.has_api_key) {
        this._toggleConfigDrawer(true);
        this._setConfigFeedback(tr("ai.needKeyHint", "请先配置 DeepSeek API Key"), true);
        return;
      }

      const list = this.panel.querySelector("#ai-messages");
      const empty = list.querySelector(".ai-empty-state");
      if (empty) empty.remove();

      // 追加用户消息气泡
      const userEl = document.createElement("div");
      userEl.className = "ai-msg ai-msg-user";
      userEl.innerHTML = `<div class="ai-msg-bubble">${escapeHtml(text).replace(/\n/g, "<br>")}</div>`;
      list.appendChild(userEl);

      // 创建助手消息容器（含思考区、工具时间线、审批卡区、正文 Markdown 区）
      const msgId = `msg_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`;
      const assistEl = document.createElement("div");
      assistEl.className = "ai-msg ai-msg-assistant";
      assistEl.dataset.msgId = msgId;
      assistEl.innerHTML = `
        <div class="ai-step-status" hidden></div>
        <details class="ai-reasoning" hidden><summary>${escapeHtml(tr("ai.reasoningTitle", "推理过程"))}</summary><pre class="ai-reasoning-body"></pre></details>
        <div class="ai-tools-timeline" hidden></div>
        <div class="ai-approvals-host"></div>
        <div class="ai-answer-body"></div>
      `;
      list.appendChild(assistEl);
      this._scrollToBottom();

      const statusEl = assistEl.querySelector(".ai-step-status");
      const reasoningBox = assistEl.querySelector(".ai-reasoning");
      const reasoningPre = assistEl.querySelector(".ai-reasoning-body");
      const toolsBox = assistEl.querySelector(".ai-tools-timeline");
      const approvalsHost = assistEl.querySelector(".ai-approvals-host");
      const answerBox = assistEl.querySelector(".ai-answer-body");
      const metricsEl = this.panel.querySelector("#ai-run-metrics");

      const ctx = this.bridge.getContext ? this.bridge.getContext() : {};
      const model = this.panel.querySelector("#ai-model-select").value;
      const permission_mode = this.panel.querySelector("#ai-perm-select").value;
      const max_steps = Number(this.panel.querySelector("#ai-cfg-maxsteps").value || 8);

      this._setRunning(true);
      this.activeRunId = null;
      this.abortController = new AbortController();

      let accText = "";
      let accReasoning = "";
      const toolDomMap = new Map();

      const flushMarkdown = () => {
        const blocks = [];
        answerBox.innerHTML = renderMarkdown(accText, blocks);
        this.sqlBlockStore.set(msgId, blocks);
        this._scrollToBottom();
      };

      const handleEvent = (eventName, data) => {
        if (eventName === "meta") {
          this.activeRunId = data.run_id || null;
          if (data.session_id) this.sessionId = data.session_id;
          metricsEl.textContent = `${data.model} · ${data.permission_mode}`;
          return;
        }
        if (eventName === "status") {
          statusEl.hidden = false;
          statusEl.textContent = data.message || "";
          return;
        }
        if (eventName === "reasoning") {
          accReasoning += data.delta || "";
          reasoningBox.hidden = false;
          reasoningPre.textContent = accReasoning;
          this._scrollToBottom();
          return;
        }
        if (eventName === "delta") {
          accText += data.delta || "";
          flushMarkdown();
          return;
        }
        if (eventName === "tool_start") {
          toolsBox.hidden = false;
          const item = document.createElement("details");
          item.className = `ai-tool-item is-running is-risk-${data.risk_level || "read"}`;
          const riskTag = data.risk_level === "high_risk"
            ? tr("ai.riskHigh", "高危")
            : (data.risk_level === "write" ? tr("ai.riskWrite", "写入") : tr("ai.riskRead", "只读"));
          item.innerHTML = `
            <summary>
              <span class="ai-tool-risk">${escapeHtml(riskTag)}</span>
              <code class="ai-tool-name">${escapeHtml(data.tool || "")}</code>
              <span class="ai-tool-summary">${escapeHtml(data.summary || "")}</span>
              <span class="ai-tool-state">${escapeHtml(tr("ai.toolRunning", "执行中…"))}</span>
            </summary>
            <div class="ai-tool-detail">
              <div class="ai-tool-kv"><strong>Args</strong><pre>${escapeHtml(JSON.stringify(data.arguments || {}, null, 2))}</pre></div>
              <div class="ai-tool-kv ai-tool-out-slot"><strong>Result</strong><pre>…</pre></div>
            </div>
          `;
          toolsBox.appendChild(item);
          toolDomMap.set(data.call_id, item);
          this._scrollToBottom();
          return;
        }
        if (eventName === "tool_result") {
          const item = toolDomMap.get(data.call_id);
          if (item) {
            item.classList.remove("is-running");
            item.classList.toggle("is-error", Boolean(data.is_error));
            item.classList.toggle("is-ok", !data.is_error);
            const stateSpan = item.querySelector(".ai-tool-state");
            if (stateSpan) {
              stateSpan.textContent = data.is_error
                ? `${tr("ai.toolErr", "失败")} · ${data.duration_ms}ms`
                : `${tr("ai.toolOk", "完成")} · ${data.duration_ms}ms`;
            }
            const outPre = item.querySelector(".ai-tool-out-slot pre");
            if (outPre) outPre.textContent = data.preview || "";
          }
          this._scrollToBottom();
          return;
        }
        if (eventName === "approval_required") {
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
          approvalsHost.appendChild(card);
          // 遵循高危确认默认聚焦安全/拒绝项
          const rejectBtn = card.querySelector('[data-ai-approval-decision="reject"]');
          if (rejectBtn) rejectBtn.focus();
          this._scrollToBottom();
          return;
        }
        if (eventName === "approval_resolved") {
          const card = approvalsHost.querySelector(`[data-approval-id="${data.approval_id}"]`);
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
          if (this.bridge.refreshUi) {
            this.bridge.refreshUi(data.scope, data);
          }
          return;
        }
        if (eventName === "error") {
          statusEl.hidden = true;
          const errDiv = document.createElement("div");
          errDiv.className = "ai-error-banner";
          errDiv.textContent = data.error || "执行失败";
          assistEl.appendChild(errDiv);
          this._scrollToBottom();
          return;
        }
        if (eventName === "done") {
          statusEl.hidden = true;
          const totalTok = data.usage?.total_tokens || 0;
          metricsEl.textContent = `${data.model} · ${data.tool_calls || 0} calls · ${totalTok ? `${totalTok} tok · ` : ""}${data.duration_ms || 0}ms`;
        }
      };

      try {
        const response = await fetch("/api/ai/chat", {
          method: "POST",
          headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
          body: JSON.stringify({
            session_id: this.sessionId,
            message: text,
            model,
            permission_mode,
            max_steps,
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
            try {
              handleEvent(evName, JSON.parse(dataLines.join("\n")));
            } catch {}
          }
        }
      } catch (err) {
        if (err.name === "AbortError") {
          statusEl.hidden = false;
          statusEl.textContent = tr("ai.aborted", "已中止生成");
        } else {
          statusEl.hidden = true;
          const errDiv = document.createElement("div");
          errDiv.className = "ai-error-banner";
          errDiv.textContent = err.message || "请求异常";
          assistEl.appendChild(errDiv);
        }
      } finally {
        this.activeRunId = null;
        this.abortController = null;
        this._setRunning(false);
        this._scrollToBottom();
      }
    },

    async _submitApproval(card, approvalId, decision, reason) {
      card.querySelectorAll("button").forEach((b) => { b.disabled = true; });
      try {
        await apiJson(`/api/ai/approvals/${encodeURIComponent(approvalId)}`, "POST", { decision, reason });
      } catch (err) {
        card.querySelectorAll("button").forEach((b) => { b.disabled = false; });
        this.bridge.notice?.(err.message || "审批提交失败", "err");
      }
    },

    _saveBounds() {
      if (!this.panel || this.maximized) return;
      const rect = this.panel.getBoundingClientRect();
      if (rect.width < 320 || rect.height < 300) return;
      try {
        localStorage.setItem(POS_STORAGE_KEY, JSON.stringify({
          left: Math.round(rect.left),
          top: Math.round(rect.top),
          width: Math.round(rect.width),
          height: Math.round(rect.height),
        }));
      } catch {}
    },

    _restoreBounds() {
      if (!this.panel) return;
      try {
        const saved = JSON.parse(localStorage.getItem(POS_STORAGE_KEY) || "null");
        if (!saved) return;
        const maxW = window.innerWidth - 24;
        const maxH = window.innerHeight - 24;
        const w = Math.max(400, Math.min(maxW, Number(saved.width) || 540));
        const h = Math.max(420, Math.min(maxH, Number(saved.height) || 640));
        const l = Math.max(12, Math.min(window.innerWidth - w - 12, Number(saved.left) || (window.innerWidth - w - 20)));
        const t = Math.max(12, Math.min(window.innerHeight - h - 12, Number(saved.top) || 56));
        this.panel.style.left = `${l}px`;
        this.panel.style.top = `${t}px`;
        this.panel.style.right = "auto";
        this.panel.style.bottom = "auto";
        this.panel.style.width = `${w}px`;
        this.panel.style.height = `${h}px`;
      } catch {}
    },

    _bindDragAndResize() {
      const handle = this.panel.querySelector("#ai-win-drag-handle");
      const resizer = this.panel.querySelector("#ai-resize-handle");

      handle.addEventListener("mousedown", (e) => {
        if (this.maximized || e.button !== 0) return;
        if (e.target.closest("button, select, input")) return;
        const rect = this.panel.getBoundingClientRect();
        const startX = e.clientX;
        const startY = e.clientY;
        const origL = rect.left;
        const origT = rect.top;
        this.panel.style.left = `${origL}px`;
        this.panel.style.top = `${origT}px`;
        this.panel.style.right = "auto";
        this.panel.style.bottom = "auto";
        document.body.style.userSelect = "none";

        const onMove = (ev) => {
          const nextL = Math.max(8, Math.min(window.innerWidth - 120, origL + (ev.clientX - startX)));
          const nextT = Math.max(8, Math.min(window.innerHeight - 60, origT + (ev.clientY - startY)));
          this.panel.style.left = `${nextL}px`;
          this.panel.style.top = `${nextT}px`;
        };
        const onUp = () => {
          document.body.style.userSelect = "";
          window.removeEventListener("mousemove", onMove);
          window.removeEventListener("mouseup", onUp);
          this._saveBounds();
        };
        window.addEventListener("mousemove", onMove);
        window.addEventListener("mouseup", onUp);
      });

      resizer.addEventListener("mousedown", (e) => {
        if (this.maximized || e.button !== 0) return;
        e.preventDefault();
        const rect = this.panel.getBoundingClientRect();
        const startX = e.clientX;
        const startY = e.clientY;
        const origW = rect.width;
        const origH = rect.height;
        this.panel.style.left = `${rect.left}px`;
        this.panel.style.top = `${rect.top}px`;
        this.panel.style.right = "auto";
        this.panel.style.bottom = "auto";
        document.body.style.userSelect = "none";

        const onMove = (ev) => {
          const w = Math.max(400, Math.min(window.innerWidth - rect.left - 12, origW + (ev.clientX - startX)));
          const h = Math.max(400, Math.min(window.innerHeight - rect.top - 12, origH + (ev.clientY - startY)));
          this.panel.style.width = `${w}px`;
          this.panel.style.height = `${h}px`;
        };
        const onUp = () => {
          document.body.style.userSelect = "";
          window.removeEventListener("mousemove", onMove);
          window.removeEventListener("mouseup", onUp);
          this._saveBounds();
        };
        window.addEventListener("mousemove", onMove);
        window.addEventListener("mouseup", onUp);
      });
    },
  };

  window.rtdbAiAssistant = controller;
})();
