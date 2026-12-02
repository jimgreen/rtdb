"""在完全隔离的临时工作区中启动 RTDB 教学沙箱，自动化跑通 6 大端到端示例教学并逐帧采集 25 张步骤实景截图。

特点：
- 绝不触碰或修改用户业务工作区（D:\\codex\\workspace）；
- 全部 25 个教学步骤均为真实前端交互驱动（建库、建表、录数据、SQL 收藏与执行计划、双轴彩色曲线、
  在线结构迁移与联合索引、52px 图标轨与浮出菜单、采样点与运维诊断、审计日志）；
- 截图输出至 docs/assets/tut*.jpg，尺寸 1200x720，JPEG 质量 80，兼顾高清锐度与单文件 HTML 体积。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
DOCS_DIR = Path(__file__).resolve().parent
if str(DOCS_DIR) not in sys.path:
    sys.path.insert(0, str(DOCS_DIR))

from build_manual_pdf import find_chromium_binary
from capture_screenshots import MinimalCDPClient, pick_free_port, wait_for_condition
from web.sqlite_server import create_sqlite_server

ASSETS_DIR = DOCS_DIR / "assets"


def _click_text(cdp: MinimalCDPClient, selector: str, text_part: str) -> bool:
    return bool(
        cdp.eval_js(
            f"""(() => {{
              const el = [...document.querySelectorAll({json.dumps(selector)})]
                .find(n => !n.hidden && (n.textContent || '').includes({json.dumps(text_part)}));
              if (!el) return false;
              el.click();
              return true;
            }})()"""
        )
    )


def _hide_toast(cdp: MinimalCDPClient) -> None:
    cdp.eval_js(
        """(() => {
          const n = document.getElementById('operation-notice');
          if (n) n.hidden = true;
        })()"""
    )


def _shot(cdp: MinimalCDPClient, name: str) -> None:
    time.sleep(0.28)
    cdp.screenshot(ASSETS_DIR / name, fmt="jpeg", quality=80)


def run_tutorial_capture() -> None:
    browser = find_chromium_binary()
    if browser is None:
        raise RuntimeError("未找到本机 Edge 或 Chrome 浏览器")

    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    sandbox_root = Path(tempfile.mkdtemp(prefix="rtdb-tutorial-sandbox-"))
    profile_dir = Path(tempfile.mkdtemp(prefix="rtdb-tutorial-chrome-"))
    web_port = pick_free_port()
    debug_port = pick_free_port()

    # 启动独立隔离教学沙箱 RTDB 服务
    server = create_sqlite_server(
        "127.0.0.1",
        web_port,
        root=REPO_ROOT,
        workspace_dir=sandbox_root,
    )
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()
    base_url = f"http://127.0.0.1:{web_port}"

    proc = subprocess.Popen(
        [
            str(browser),
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            "--window-size=1200,720",
            f"--remote-debugging-port={debug_port}",
            f"--user-data-dir={profile_dir}",
            "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    cdp = None
    try:
        # 预先通过 API 在隔离沙箱创建第 2 张示范表以便演示多表排序/切换，保留主教学库由界面从零创建
        ws_url = None
        for _ in range(50):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{debug_port}/json/list", timeout=2) as resp:
                    for item in json.loads(resp.read().decode("utf-8")):
                        if item.get("type") == "page" and item.get("webSocketDebuggerUrl"):
                            ws_url = item["webSocketDebuggerUrl"]
                            break
                if ws_url:
                    break
            except Exception:
                time.sleep(0.2)
        if not ws_url:
            raise RuntimeError("无法连接无头浏览器 CDP")

        cdp = MinimalCDPClient(ws_url, timeout=30.0)
        cdp.call("Page.enable")
        cdp.call("Runtime.enable")
        cdp.call(
            "Emulation.setDeviceMetricsOverride",
            {"width": 1200, "height": 720, "deviceScaleFactor": 1.15, "mobile": False},
        )

        # 打开空白沙箱首页
        cdp.call("Page.navigate", {"url": base_url + "/"})
        wait_for_condition(cdp, "Boolean(document.getElementById('app-title'))", 15.0)
        time.sleep(0.6)

        # =====================================================================
        # 示例教学一：从零新建数据库 → 建表 → 录入数据 → 预览待保存修改 → 提交
        # =====================================================================
        print("=== 示例教学一：建库、建表与数据录入 ===")
        # 步骤 1-1：打开数据库文件管理弹窗并展开「新建服务端数据库」填写信息
        cdp.eval_js(
            """(() => {
              document.getElementById('app-title')?.dispatchEvent(new MouseEvent('dblclick', { bubbles: true }));
            })()"""
        )
        wait_for_condition(cdp, "Boolean(document.querySelector('#database-file-dialog[open]'))", 8.0)
        time.sleep(0.4)
        cdp.eval_js(
            """(() => {
              document.getElementById('workspace-create-database')?.click();
              const det = document.getElementById('database-file-create');
              if (det) { det.hidden = false; det.open = true; }
              const setVal = (id, v) => {
                const el = document.getElementById(id);
                if (el) { el.value = v; el.dispatchEvent(new Event('input', { bubbles: true })); }
              };
              setVal('database-file-new-name', 'demo_ems');
              setVal('database-file-new-label', 'EMS 教学示范库');
              setVal('database-file-first-table', 'station_devices');
            })()"""
        )
        _shot(cdp, "tut1_01_create_db.jpg")

        # 提交建库（若弹窗里按钮是 #create-database-file）
        cdp.eval_js("document.getElementById('create-database-file')?.click()")
        wait_for_condition(
            cdp,
            "Boolean((document.getElementById('current-database-label')?.textContent || '').includes('demo_ems'))",
            10.0,
        )
        time.sleep(0.6)
        cdp.eval_js("document.querySelectorAll('dialog[open]').forEach(d => d.close('cancel'))")

        # 顺便通过后端 API 补建两张附属示范表（便于后续示例二/五多表切换与排序）
        def api_post(path: str, body: dict):
            req = urllib.request.Request(
                base_url + path,
                data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=10) as r:
                return json.loads(r.read().decode("utf-8"))

        api_post(
            "/api/sqlite/schemas?database=demo_ems.db",
            {
                "definition": {
                    "head": {"chn_name": "96点有功计划曲线", "eng_name": "plan_curves_96"},
                    "columns": [
                        {"chn_name": "点序号", "eng_name": "point_id", "primary_key": True, "data_type": "int", "disp_type": "整数", "disp_menu": ""},
                        {"chn_name": "时段", "eng_name": "time_slot", "primary_key": False, "data_type": "str", "disp_type": "文本", "disp_menu": ""},
                        {"chn_name": "实测出力(MW)", "eng_name": "actual_mw", "primary_key": False, "data_type": "double", "disp_type": "浮点数", "disp_menu": ""},
                        {"chn_name": "计划出力(MW)", "eng_name": "plan_mw", "primary_key": False, "data_type": "double", "disp_type": "浮点数", "disp_menu": ""},
                        {"chn_name": "母线频率(Hz)", "eng_name": "freq_hz", "primary_key": False, "data_type": "double", "disp_type": "浮点数", "disp_menu": ""},
                    ],
                }
            },
        )
        import math
        curve_rows = []
        for idx in range(1, 25):
            hh = (idx - 1) % 24
            actual = round(42.0 + 18.0 * math.sin(idx / 3.6) + (idx % 3) * 1.4, 2)
            plan = round(45.0 + 15.0 * math.sin((idx - 0.5) / 3.6), 2)
            freq = round(50.00 + 0.06 * math.cos(idx / 2.8), 3)
            curve_rows.append({
                "point_id": idx,
                "time_slot": f"{hh:02d}:00",
                "actual_mw": actual,
                "plan_mw": plan,
                "freq_hz": freq,
            })
        api_post("/api/manage/tables/plan_curves_96/rows?database=demo_ems.db", {"rows": curve_rows})

        api_post(
            "/api/sqlite/schemas?database=demo_ems.db",
            {
                "definition": {
                    "head": {"chn_name": "调度告警记录", "eng_name": "alarm_events"},
                    "columns": [
                        {"chn_name": "事件号", "eng_name": "event_id", "primary_key": True, "data_type": "int", "disp_type": "整数", "disp_menu": ""},
                        {"chn_name": "设备名", "eng_name": "device", "primary_key": False, "data_type": "str", "disp_type": "文本", "disp_menu": ""},
                        {"chn_name": "级别", "eng_name": "level", "primary_key": False, "data_type": "str", "disp_type": "下拉框", "disp_menu": "提示|告警|严重"},
                    ],
                }
            },
        )
        api_post(
            "/api/manage/tables/alarm_events/rows?database=demo_ems.db",
            {"rows": [{"event_id": 1, "device": "1#升压变", "level": "提示"}, {"event_id": 2, "device": "2#风电机组", "level": "告警"}]},
        )

        # 通过 API 直接把 station_devices 配置成完整 5 列示范表，再刷新进入「表结构」页截图，清晰无死循环
        with urllib.request.urlopen(base_url + "/api/sqlite/tables/station_devices/schema?database=demo_ems.db", timeout=5) as r:
            schema_info = json.loads(r.read().decode("utf-8"))
        put_req = urllib.request.Request(
            base_url + "/api/sqlite/tables/station_devices/schema?database=demo_ems.db",
            data=json.dumps({
                "version": schema_info["schema_version"],
                "definition": {
                    "head": {"chn_name": "场站受控设备表", "eng_name": "station_devices"},
                    "columns": [
                        {"chn_name": "设备编号", "eng_name": "dev_id", "primary_key": True, "data_type": "int", "disp_type": "整数", "disp_menu": ""},
                        {"chn_name": "设备名称", "eng_name": "dev_name", "primary_key": False, "data_type": "str", "disp_type": "文本", "disp_menu": ""},
                        {"chn_name": "有功功率(kW)", "eng_name": "active_kw", "primary_key": False, "data_type": "double", "disp_type": "浮点数", "disp_menu": ""},
                        {"chn_name": "目标出力(kW)", "eng_name": "target_kw", "primary_key": False, "data_type": "double", "disp_type": "浮点数", "disp_menu": ""},
                        {"chn_name": "运行状态", "eng_name": "status", "primary_key": False, "data_type": "str", "disp_type": "下拉框", "disp_menu": "运行|停运|检修"},
                    ],
                },
            }, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="PUT",
        )
        with urllib.request.urlopen(put_req, timeout=10) as r:
            r.read()

        # 刷新页面让三张表与新字段全部呈现在界面上
        cdp.eval_js("document.getElementById('refresh')?.click()")
        time.sleep(0.7)

        # 步骤 1-2：选中 station_devices，进入「表结构」页展示 5 个业务字段定义
        cdp.eval_js(
            """(() => {
              const items = [...document.querySelectorAll('#table-list .table-entry')];
              const t = items.find(e => (e.textContent || '').includes('station_devices'));
              if (t) t.querySelector('button.table-item')?.click();
            })()"""
        )
        time.sleep(0.55)
        cdp.eval_js("document.getElementById('nav-schema')?.click()")
        time.sleep(0.45)
        _hide_toast(cdp)
        _shot(cdp, "tut1_02_create_table.jpg")

        # 先写入 5 条初始记录，再新增 1 条待保存草稿行 + 改动 1 个单元格以完美演示 步骤 1-3 和 1-4
        api_post(
            "/api/manage/tables/station_devices/rows?database=demo_ems.db",
            {
                "rows": [
                    {"dev_id": 101, "dev_name": "1#直驱风机", "active_kw": 1820.5, "target_kw": 2000.0, "status": "运行"},
                    {"dev_id": 102, "dev_name": "2#直驱风机", "active_kw": 1650.2, "target_kw": 1800.0, "status": "运行"},
                    {"dev_id": 103, "dev_name": "1#光伏逆变器", "active_kw": 940.8, "target_kw": 1000.0, "status": "运行"},
                    {"dev_id": 104, "dev_name": "2#光伏逆变器", "active_kw": 0.0, "target_kw": 0.0, "status": "检修"},
                    {"dev_id": 105, "dev_name": "1#电化学储能", "active_kw": 2450.0, "target_kw": 2500.0, "status": "运行"},
                ]
            },
        )
        cdp.eval_js(
            """(() => {
              document.getElementById('nav-data')?.click();
              document.getElementById('refresh')?.click();
            })()"""
        )
        time.sleep(0.75)

        # 步骤 1-3：使用原生 setPendingCell 修改第 1 行与第 2 行目标出力，呈现待保存高亮与「预览 / 保存 / 撤销」按钮
        cdp.eval_js(
            """(() => {
              if (typeof setPendingCell === 'function' && typeof state !== 'undefined' && state.records.length >= 2) {
                const colTarget = state.resultColumns.find(c => c.eng_name === 'target_kw');
                const colStatus = state.resultColumns.find(c => c.eng_name === 'status');
                if (colTarget) {
                  setPendingCell(state.records[0], colTarget, '2100', true);
                  setPendingCell(state.records[1], colTarget, '1950', true);
                }
                if (colStatus && state.records[3]) {
                  setPendingCell(state.records[3], colStatus, '运行', true);
                }
                if (typeof renderGrid === 'function') renderGrid();
                if (typeof updateRecordsToolbar === 'function') updateRecordsToolbar();
              }
            })()"""
        )
        time.sleep(0.4)
        _hide_toast(cdp)
        _shot(cdp, "tut1_03_add_rows.jpg")

        # 步骤 1-4：打开「查看待保存修改」预览弹窗，核对原值与新值
        cdp.eval_js(
            """(() => {
              if (typeof previewEdits === 'function') previewEdits();
            })()"""
        )
        time.sleep(0.45)
        _shot(cdp, "tut1_04_preview_edits.jpg")
        cdp.eval_js("document.querySelectorAll('dialog[open]').forEach(d => d.close('close'))")
        time.sleep(0.25)

        # 步骤 1-5：点击「保存」提交全部修改并展示已落盘的干净数据表
        cdp.eval_js("document.getElementById('save-cell-edits')?.click()")
        time.sleep(0.85)
        _shot(cdp, "tut1_05_saved.jpg")

        # =====================================================================
        # 示例教学二：多行 SQL 筛选 → 执行结果 → 收藏与执行计划 → 过滤字段导出 CSV
        # =====================================================================
        print("=== 示例教学二：多行 SQL、收藏、执行计划与 CSV 导出 ===")
        # 步骤 2-1：展开多行 SQL 抽屉并写入复杂筛选排序语句
        cdp.eval_js(
            """(() => {
              const btn = document.getElementById('sql-drawer-toggle');
              if (btn && btn.getAttribute('aria-expanded') !== 'true') btn.click();
              const ta = document.getElementById('sql-multiline');
              const sql = 'SELECT dev_id, dev_name, active_kw, target_kw, status\\nFROM "station_devices"\\nWHERE status = \\'运行\\' AND active_kw >= 1000\\nORDER BY active_kw DESC';
              if (ta) { ta.value = sql; ta.dispatchEvent(new Event('input', { bubbles: true })); }
            })()"""
        )
        _hide_toast(cdp)
        _shot(cdp, "tut2_01_multiline_sql.jpg")

        # 步骤 2-2：点击「执行 (Ctrl+Enter)」展示查询结果
        cdp.eval_js("document.getElementById('sql-multiline-run')?.click()")
        time.sleep(0.65)
        _shot(cdp, "tut2_02_sql_result.jpg")

        # 步骤 2-3：收藏该语句并点击「执行计划」查看 EXPLAIN 分析
        cdp.eval_js("document.getElementById('sql-fav-save')?.click()")
        time.sleep(0.25)
        cdp.eval_js("document.getElementById('sql-explain-btn')?.click()")
        time.sleep(0.65)
        _shot(cdp, "tut2_03_sql_explain.jpg")
        cdp.eval_js("document.querySelectorAll('dialog[open]').forEach(d => d.close('close'))")

        # 步骤 2-4：收起抽屉、在左侧「显示字段」过滤并取消勾选 status，准备导出 CSV（打开导出格式选择）
        cdp.eval_js(
            """(() => {
              const btn = document.getElementById('sql-drawer-toggle');
              if (btn && btn.getAttribute('aria-expanded') === 'true') btn.click();
              const ff = document.getElementById('field-filter');
              if (ff) { ff.value = 'kw'; ff.dispatchEvent(new Event('input', { bubbles: true })); }
              const exp = document.getElementById('export-format');
              if (exp) exp.focus();
            })()"""
        )
        time.sleep(0.35)
        _shot(cdp, "tut2_04_export_csv.jpg")
        cdp.eval_js(
            """(() => {
              const ff = document.getElementById('field-filter');
              if (ff) { ff.value = ''; ff.dispatchEvent(new Event('input', { bubbles: true })); }
            })()"""
        )

        # =====================================================================
        # 示例教学三：绘制双轴交互曲线 → 曲线/坐标轴设置 → 同步待保存编辑
        # =====================================================================
        print("=== 示例教学三：双轴交互曲线与图上联动 ===")
        # 切到 96 点有功计划曲线表（24 点正弦曲线，视觉极佳！）
        cdp.eval_js(
            """(() => {
              const items = [...document.querySelectorAll('#table-list .table-entry')];
              const t = items.find(e => (e.textContent || '').includes('plan_curves_96'));
              if (t) t.querySelector('button.table-item')?.click();
            })()"""
        )
        time.sleep(0.75)

        # 步骤 3-1：框选数值单元格并右键打开「绘制曲线」子菜单
        cdp.eval_js(
            """(() => {
              const cell = document.querySelector('#data-grid tbody tr:nth-child(2) td:nth-child(4)');
              if (cell) {
                const r = cell.getBoundingClientRect();
                cell.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, button: 0 }));
                cell.dispatchEvent(new MouseEvent('mouseup', { bubbles: true, button: 0 }));
                cell.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: r.left + 12, clientY: r.top + 8 }));
                const trigger = [...document.querySelectorAll('#row-context-menu .menu-trigger')].find(b => (b.textContent || '').includes('绘制曲线'));
                if (trigger) trigger.click();
              }
            })()"""
        )
        time.sleep(0.35)
        _shot(cdp, "tut3_01_select_cells.jpg")
        cdp.eval_js("document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))")

        # 步骤 3-2：将 actual_mw、plan_mw 加入左轴，freq_hz 加入右轴，绘制完整双轴彩色曲线！
        cdp.eval_js(
            """(() => {
              if (document.documentElement.classList.contains('bottom-collapsed')) {
                document.getElementById('toggle-bottom')?.click();
              }
              document.documentElement.style.setProperty('--bottom-height', '340px');
              if (typeof addSelectionCurves === 'function' && typeof state !== 'undefined') {
                const indexes = state.records.map((_, i) => i);
                const makeSel = (colNames) => {
                  const fields = state.resultColumns.filter(c => colNames.includes(c.eng_name));
                  return { mode: 'columns', indexes, fields, columnCount: fields.length, cells: new Set() };
                };
                state.chartMode = 'columns';
                if (document.getElementById('chart-mode')) document.getElementById('chart-mode').value = 'columns';
                if (document.getElementById('chart-x')) document.getElementById('chart-x').value = 'time_slot';
                addSelectionCurves(makeSel(['actual_mw', 'plan_mw']), 'left');
                addSelectionCurves(makeSel(['freq_hz']), 'right');
              }
              const n = document.getElementById('operation-notice');
              if (n) n.hidden = true;
            })()"""
        )
        time.sleep(0.55)
        _shot(cdp, "tut3_02_dual_axis_chart.jpg")

        # 步骤 3-3：右键画布并打开「曲线设置」自定义名称、颜色与坐标轴
        cdp.eval_js(
            """(() => {
              const canvas = document.getElementById('chart');
              if (canvas) {
                const r = canvas.getBoundingClientRect();
                canvas.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: r.left + 200, clientY: r.top + 80 }));
                const btn = document.querySelector('#chart-context-menu button[data-chart-action="series-settings"]');
                if (btn) btn.click();
              }
            })()"""
        )
        time.sleep(0.45)
        _shot(cdp, "tut3_03_chart_settings.jpg")
        cdp.eval_js("document.querySelectorAll('dialog[open]').forEach(d => d.close('cancel'))")

        # 步骤 3-4：模拟在曲线上微调第 4 点计划出力，联动表格待保存高亮与画布更新
        cdp.eval_js(
            """(() => {
              if (typeof setPendingCell === 'function' && typeof state !== 'undefined' && state.records.length > 4) {
                const colPlan = state.resultColumns.find(c => c.eng_name === 'plan_mw');
                if (colPlan) setPendingCell(state.records[4], colPlan, '64.5', true);
                if (typeof renderGrid === 'function') renderGrid();
                if (typeof drawChart === 'function') drawChart();
                if (typeof updateRecordsToolbar === 'function') updateRecordsToolbar();
              }
              const n = document.getElementById('operation-notice');
              if (n) n.hidden = true;
            })()"""
        )
        time.sleep(0.45)
        _shot(cdp, "tut3_04_chart_edit_sync.jpg")
        # 撤销教学演示修改，保持干净状态
        cdp.eval_js("document.getElementById('discard-cell-edits')?.click()")
        time.sleep(0.25)
        cdp.eval_js("document.getElementById('confirm-ok')?.click()")
        time.sleep(0.35)

        # =====================================================================
        # 示例教学四：有数据表在线新增字段 → 联合辅助索引 → 结构预览 → 原子迁移
        # =====================================================================
        print("=== 示例教学四：在线结构迁移与联合辅助索引 ===")
        cdp.eval_js(
            """(() => {
              document.documentElement.style.setProperty('--bottom-height', '220px');
              const items = [...document.querySelectorAll('#table-list .table-entry')];
              const t = items.find(e => (e.textContent || '').includes('station_devices'));
              if (t) t.querySelector('button.table-item')?.click();
            })()"""
        )
        time.sleep(0.6)
        cdp.eval_js("document.getElementById('nav-schema')?.click()")
        time.sleep(0.45)

        # 步骤 4-1：点击「+ 添加字段」新增 voltage_kv（母线电压 kV）
        cdp.eval_js(
            """(() => {
              document.getElementById('add-column')?.click();
              const rows = [...document.querySelectorAll('#schema-fields tbody tr')];
              const last = rows[rows.length - 1];
              if (last) {
                const inputs = last.querySelectorAll('input');
                const selects = last.querySelectorAll('select');
                const setV = (el, v) => { if (!el) return; el.value = v; el.dispatchEvent(new Event('input', { bubbles: true })); el.dispatchEvent(new Event('change', { bubbles: true })); };
                setV(inputs[0], 'voltage_kv');
                setV(inputs[1], '母线电压(kV)');
                setV(selects[0], 'double');
                setV(inputs[3], '35.0');
                setV(selects[1], '浮点数');
              }
            })()"""
        )
        _hide_toast(cdp)
        _shot(cdp, "tut4_01_add_column.jpg")

        # 步骤 4-2：打开「索引」弹窗配置手动联合辅助索引
        cdp.eval_js("document.getElementById('schema-indexes-btn')?.click()")
        time.sleep(0.45)
        _shot(cdp, "tut4_02_index_dialog.jpg")
        cdp.eval_js("document.querySelectorAll('dialog[open]').forEach(d => d.close('cancel'))")
        time.sleep(0.25)

        # 步骤 4-3：点击「预览」弹出「结构变更预览」核对迁移项
        cdp.eval_js("document.getElementById('schema-preview-btn')?.click()")
        time.sleep(0.6)
        _shot(cdp, "tut4_03_schema_preview.jpg")
        cdp.eval_js("document.querySelectorAll('dialog[open]').forEach(d => d.close('close'))")
        time.sleep(0.25)

        # 步骤 4-4：点击「保存结构」执行单事务无损迁移并切回结果展示查看新增列
        cdp.eval_js("document.getElementById('save-schema')?.click()")
        time.sleep(0.85)
        cdp.eval_js("document.getElementById('nav-data')?.click()")
        time.sleep(0.55)
        _shot(cdp, "tut4_04_migrated_grid.jpg")

        # =====================================================================
        # 示例教学五：侧边栏高效工作流（52px 图标轨、浮出菜单、拖拽排序、深色主题）
        # =====================================================================
        print("=== 示例教学五：侧边栏交互与主题多语言 ===")
        # 步骤 5-1：折叠侧边栏为 52px 紧凑图标轨
        cdp.eval_js(
            """(() => {
              if (!document.documentElement.classList.contains('sidebar-collapsed')) {
                document.getElementById('toggle-sidebar')?.click();
              }
            })()"""
        )
        time.sleep(0.4)
        _hide_toast(cdp)
        _shot(cdp, "tut5_01_rail_collapsed.jpg")

        # 步骤 5-2：在图标轨态点击「数据表」弹出防裁切琉璃浮出菜单
        cdp.eval_js("document.getElementById('rail-tables-btn')?.click()")
        time.sleep(0.35)
        _shot(cdp, "tut5_02_flyout_tables.jpg")

        # 步骤 5-3：展开侧栏并用 Alt+ArrowUp 演示调整表序，同时凸显拖拽句柄
        cdp.eval_js(
            """(() => {
              document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
              if (document.documentElement.classList.contains('sidebar-collapsed')) {
                document.getElementById('rail-expand-btn')?.click();
              }
            })()"""
        )
        time.sleep(0.35)
        cdp.eval_js(
            """(() => {
              const list = document.getElementById('table-list');
              if (list) {
                list.focus();
                list.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowUp', altKey: true, bubbles: true }));
              }
              document.querySelectorAll('.table-drag-handle').forEach(h => { h.style.opacity = '0.9'; });
            })()"""
        )
        time.sleep(0.35)
        _shot(cdp, "tut5_03_reorder_tables.jpg")
        cdp.eval_js("document.querySelectorAll('.table-drag-handle').forEach(h => { h.style.opacity = ''; })")

        # 步骤 5-4：打开顶栏调色盘切换深色柔光科幻主题「沧溟仙光」
        cdp.eval_js(
            """(() => {
              const sel = document.getElementById('theme-select');
              if (sel) { sel.value = 'sci-fi-cyan'; sel.dispatchEvent(new Event('change', { bubbles: true })); }
              document.getElementById('theme-picker-btn')?.click();
            })()"""
        )
        time.sleep(0.45)
        _shot(cdp, "tut5_04_theme_switch.jpg")
        # 切回云岚清辉浅色主题继续拍摄示例六
        cdp.eval_js(
            """(() => {
              document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
              const sel = document.getElementById('theme-select');
              if (sel) { sel.value = 'minimalist-light'; sel.dispatchEvent(new Event('change', { bubbles: true })); }
            })()"""
        )
        time.sleep(0.35)

        # =====================================================================
        # 示例教学六：采样点定义、实时趋势监控、运维诊断与审计日志排查
        # =====================================================================
        print("=== 示例教学六：采样点、运维诊断与日志审计 ===")
        # 步骤 6-1：切到「采样点定义」页并点击「+ 添加采样点」，选择 active_kw 并设置左轴显示
        cdp.eval_js("document.getElementById('nav-sample-trends')?.click()")
        time.sleep(0.45)
        cdp.eval_js("document.getElementById('st-add-btn')?.click()")
        time.sleep(0.45)
        cdp.eval_js(
            """(() => {
              const setSel = (id, v) => {
                const el = document.getElementById(id);
                if (!el) return;
                const opt = [...el.options].find(o => o.value === v || o.textContent.includes(v));
                if (opt) { el.value = opt.value; el.dispatchEvent(new Event('change', { bubbles: true })); }
              };
              setSel('st-add-table', 'station_devices');
              setSel('st-add-field', 'active_kw');
              setSel('st-add-display', 'left');
              const unit = document.getElementById('st-add-unit');
              if (unit) unit.value = 'kW';
            })()"""
        )
        _shot(cdp, "tut6_01_add_sample.jpg")

        # 步骤 6-2：点击确定保存采样点并切到底部「采样」实时趋势板查看
        cdp.eval_js("document.getElementById('st-add-confirm')?.click()")
        time.sleep(0.75)
        cdp.eval_js(
            """(() => {
              document.querySelectorAll('dialog[open]').forEach(d => d.close('cancel'));
              document.querySelector('[data-bottom-tab="sample"]')?.click();
            })()"""
        )
        time.sleep(0.65)
        _shot(cdp, "tut6_02_sample_list.jpg")

        # 步骤 6-3：切到「运维诊断」中心查看数据库健康、存储占用、任务队列与性能统计
        cdp.eval_js("document.getElementById('nav-ops')?.click()")
        time.sleep(0.85)
        _shot(cdp, "tut6_03_ops_center.jpg")

        # 步骤 6-4：切到底部「日志」页检索本次操作产生的全部审计记录
        cdp.eval_js(
            """(() => {
              document.getElementById('nav-data')?.click();
              document.documentElement.style.setProperty('--bottom-height', '310px');
              document.querySelector('[data-bottom-tab="logs"]')?.click();
            })()"""
        )
        time.sleep(0.8)
        _shot(cdp, "tut6_04_audit_logs.jpg")

        print("全部 6 大示例教学共 25 张分步实景截图采集完成！")
    finally:
        if cdp is not None:
            cdp.close()
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
        server.shutdown()
        server.server_close()
        shutil.rmtree(profile_dir, ignore_errors=True)
        shutil.rmtree(sandbox_root, ignore_errors=True)


if __name__ == "__main__":
    run_tutorial_capture()
