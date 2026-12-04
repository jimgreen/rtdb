"""在完全隔离的临时工作区中启动 RTDB 服务与本地 Mock DeepSeek 端点，
采集软件说明书全部缺图操作章节的真实浏览器实景截图（共 16 张）。

特性：
- 绝不触碰用户真实业务目录；
- 使用项目内置纯标准库 MinimalCDPClient 驱动本机 Edge / Chrome 无头渲染；
- 统一 1200×720 视口（5:3 规范画幅），确保在网页和 A4 PDF 中均清晰可读、绝不超宽；
- 涵盖：多级目录树（分级字号）、本地文件免导入会话、表格筛选/排序、批量编辑、数据导入、
  双轴曲线图上改数、整库快照管理、存储维护弹窗、快捷键速查、MCP 工具发现、以及
  AI 助手工作台全套功能（全景、配置抽屉、队列与 Steer 插入、HITL 审批卡、宽屏分屏结果页、
  历史检索高亮与确认删除）。
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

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


# ---------------------------------------------------------------------------
# 本地 Mock DeepSeek OpenAI-Compatible 流式服务器（100% 走通真实前后端 SSE）
# ---------------------------------------------------------------------------

class MockDeepSeekState:
    """控制各演示轮次的流式响应、延时与工具调用脚本。"""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.hold_slow_run = threading.Event()
        self.slow_started = threading.Event()


def start_mock_deepseek_server(state: MockDeepSeekState) -> tuple[ThreadingHTTPServer, str]:
    """启动本地 OpenAI Chat Completions 兼容流式 Mock 服务器。"""

    def _write_sse(handler: BaseHTTPRequestHandler, obj: dict[str, Any]) -> None:
        chunk = f"data: {json.dumps(obj, ensure_ascii=False)}\n\n".encode("utf-8")
        handler.wfile.write(chunk)
        handler.wfile.flush()

    class MockHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            if self.path.rstrip("/").endswith("/models"):
                body = json.dumps({
                    "object": "list",
                    "data": [
                        {"id": "deepseek-chat", "object": "model"},
                        {"id": "deepseek-reasoner", "object": "model"},
                    ],
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_error(404)

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0") or 0)
            raw = self.rfile.read(length) if length > 0 else b"{}"
            payload = json.loads(raw.decode("utf-8"))
            messages = payload.get("messages") or []
            stream = bool(payload.get("stream", False))

            # 识别最近一条用户消息与是否已有 tool 返回
            last_user = ""
            has_tool_result = False
            for m in messages:
                role = m.get("role")
                if role == "user":
                    last_user = str(m.get("content") or "")
                elif role == "tool":
                    has_tool_result = True

            # 联通性测试非流式请求（max_tokens <= 8 或含 "OK"）
            if not stream:
                body = json.dumps({
                    "id": "mock-test-1",
                    "object": "chat.completion",
                    "choices": [{
                        "index": 0,
                        "message": {"role": "assistant", "content": "OK"},
                        "finish_reason": "stop",
                    }],
                    "usage": {"prompt_tokens": 12, "completion_tokens": 2, "total_tokens": 14},
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()

            try:
                # 场景 A：触发写操作人工审批（HITL）
                if "调高" in last_user or "修改阈值" in last_user or "审批" in last_user:
                    if not has_tool_result:
                        _write_sse(self, {
                            "choices": [{"index": 0, "delta": {
                                "reasoning_content": "用户要求将 2 号主变高负荷告警阈值从 85.0 调整为 92.5，属于数据修改操作，调用 rtdb_edit_cells 并等待人工审批确认。"
                            }}]
                        })
                        time.sleep(0.08)
                        _write_sse(self, {
                            "choices": [{"index": 0, "delta": {
                                "tool_calls": [{
                                    "index": 0,
                                    "id": "call_edit_001",
                                    "type": "function",
                                    "function": {
                                        "name": "rtdb_execute_sql",
                                        "arguments": json.dumps({
                                            "workspace": ".",
                                            "database": "demo_grid_main.db",
                                            "table": "substation_telemetry",
                                            "sql": "UPDATE substation_telemetry SET alarm_limit = 92.5, status = '已调优' WHERE id = 2",
                                            "confirm": "substation_telemetry",
                                        }, ensure_ascii=False),
                                    },
                                }]
                            }}]
                        })
                        _write_sse(self, {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]})
                    else:
                        _write_sse(self, {
                            "choices": [{"index": 0, "delta": {
                                "content": "已根据人工审批结果完成处理：\n\n- 目标表：`substation_telemetry`（第 2 行，2号主变）\n- 调整字段：`alarm_limit` → `92.5`、`status` → `已调优`\n- 审计与事务回执已自动记录。"
                            }}]
                        })
                        _write_sse(self, {
                            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                            "usage": {"prompt_tokens": 410, "completion_tokens": 78, "total_tokens": 488},
                        })

                # 场景 B：长时间运行用于演示排队（Queue）+ 运行中插入修正（Steer）
                elif "全景巡检" in last_user:
                    if not has_tool_result:
                        _write_sse(self, {
                            "choices": [{"index": 0, "delta": {
                                "reasoning_content": "正在对当前数据库全部遥测点执行全景巡检，先通过只读查询获取负荷排名前 5 的主变设备。"
                            }}]
                        })
                        _write_sse(self, {
                            "choices": [{"index": 0, "delta": {
                                "tool_calls": [{
                                    "index": 0,
                                    "id": "call_sql_slow",
                                    "type": "function",
                                    "function": {
                                        "name": "rtdb_execute_sql",
                                        "arguments": json.dumps({
                                            "workspace": ".",
                                            "database": "demo_grid_main.db",
                                            "table": "substation_telemetry",
                                            "sql": "SELECT station_name, device_name, active_power, oil_temp, status FROM substation_telemetry ORDER BY active_power DESC LIMIT 5"
                                        }, ensure_ascii=False),
                                    },
                                }]
                            }}]
                        })
                        _write_sse(self, {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]})
                    else:
                        state.slow_started.set()
                        _write_sse(self, {
                            "choices": [{"index": 0, "delta": {
                                "reasoning_content": "已收到数据库实时遥测结果，正在结合补充筛选条件汇总异常点与 SQL 建议..."
                            }}]
                        })
                        # 等待脚本采集完排队 + Steer 实时帧后再放行
                        state.hold_slow_run.wait(timeout=20.0)
                        _write_sse(self, {
                            "choices": [{"index": 0, "delta": {
                                "content": "### 秦岭变电站全景巡检简报\n\n已结合实时补充要求（重点标出油温 > 65℃ 设备）完成核查：\n\n| 厂站 | 设备 | 有功功率 (MW) | 油温 (℃) | 状态 |\n| --- | --- | ---: | ---: | --- |\n| 秦岭变电站 | 2号主变 | **148.6** | **69.4** | 越限告警 |\n| 秦岭变电站 | 1号主变 | 132.4 | 62.1 | 正常运行 |\n| 秦岭变电站 | 3号主变 | 118.2 | 58.3 | 正常运行 |\n\n```sql\nSELECT station_name, device_name, active_power, oil_temp, alarm_limit\nFROM substation_telemetry\nWHERE oil_temp > 65.0\nORDER BY oil_temp DESC;\n```"
                            }}]
                        })
                        _write_sse(self, {
                            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                            "usage": {"prompt_tokens": 620, "completion_tokens": 186, "total_tokens": 806},
                        })

                # 场景 C：标准只读查数与 SQL 生成（结果直览页 + 分屏展示）
                else:
                    if not has_tool_result:
                        _write_sse(self, {
                            "choices": [{"index": 0, "delta": {
                                "reasoning_content": "先查询当前数据库的表结构与核心遥测负荷分布，确保统计指标和推荐 SQL 字段名 100% 准确。"
                            }}]
                        })
                        _write_sse(self, {
                            "choices": [{"index": 0, "delta": {
                                "tool_calls": [{
                                    "index": 0,
                                    "id": "call_sql_read",
                                    "type": "function",
                                    "function": {
                                        "name": "rtdb_execute_sql",
                                        "arguments": json.dumps({
                                            "workspace": ".",
                                            "database": "demo_grid_main.db",
                                            "table": "substation_telemetry",
                                            "sql": "SELECT device_name, voltage_kv, active_power, oil_temp, status FROM substation_telemetry ORDER BY active_power DESC"
                                        }, ensure_ascii=False),
                                    },
                                }]
                            }}]
                        })
                        _write_sse(self, {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]})
                    else:
                        answer = (
                            "### 变电站主变负荷与油温诊断报告\n\n"
                            "根据当前表 `substation_telemetry` 实测数据，全站 **6 台核心设备**运行概览如下：\n\n"
                            "| 设备名称 | 电压等级 (kV) | 有功功率 (MW) | 油温 (℃) | 运行状态 |\n"
                            "| --- | ---: | ---: | ---: | --- |\n"
                            "| 2号主变 | 220.4 | **148.6** | **69.4** | 越限告警 |\n"
                            "| 1号主变 | 221.1 | 132.4 | 62.1 | 正常运行 |\n"
                            "| 3号主变 | 219.8 | 118.2 | 58.3 | 正常运行 |\n"
                            "| 4号主变 | 110.5 | 86.5 | 51.2 | 正常运行 |\n\n"
                            "#### 重点结论与复核 SQL\n"
                            "1. **2号主变**当前有功功率 `148.6 MW`、油温 `69.4℃`，高于预警基线，建议立即联动冷却风组。\n"
                            "2. 可点击下方代码块右上角「**填入 SQL 栏**」或「**立即执行**」，在主表直接定位重载设备：\n\n"
                            "```sql\n"
                            "SELECT id, station_name, device_name, active_power, oil_temp, alarm_limit, status\n"
                            "FROM substation_telemetry\n"
                            "WHERE active_power >= 120.0 OR oil_temp >= 65.0\n"
                            "ORDER BY active_power DESC;\n"
                            "```"
                        )
                        _write_sse(self, {
                            "choices": [{"index": 0, "delta": {"content": answer}}]
                        })
                        _write_sse(self, {
                            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                            "usage": {"prompt_tokens": 528, "completion_tokens": 215, "total_tokens": 743},
                        })

                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                return

    port = pick_free_port()
    srv = ThreadingHTTPServer(("127.0.0.1", port), MockHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, f"http://127.0.0.1:{port}/v1"


# ---------------------------------------------------------------------------
# 辅助函数
# ---------------------------------------------------------------------------

def _http_json(base_url: str, path: str, method: str = "GET", body: dict[str, Any] | None = None) -> Any:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        f"{base_url}{path}",
        data=data,
        method=method,
        headers={"Content-Type": "application/json"} if data is not None else {},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _hide_toast(cdp: MinimalCDPClient) -> None:
    cdp.eval_js(
        """(() => {
          const n = document.getElementById('operation-notice');
          if (n) n.hidden = true;
        })()"""
    )


def _shot(cdp: MinimalCDPClient, filename: str, wait_s: float = 0.35) -> None:
    time.sleep(wait_s)
    out = ASSETS_DIR / filename
    cdp.screenshot(out, fmt="jpeg", quality=82)
    print(f"[SHOT] {filename} ({out.stat().st_size // 1024} KB)")


def _set_file_input(cdp: MinimalCDPClient, css_selector: str, file_path: Path) -> None:
    doc = cdp.call("DOM.getDocument", {"depth": -1})
    root_id = doc["root"]["nodeId"]
    node = cdp.call("DOM.querySelector", {"nodeId": root_id, "selector": css_selector})
    node_id = node.get("nodeId")
    if not node_id:
        raise RuntimeError(f"未找到文件输入元素: {css_selector}")
    cdp.call("DOM.setFileInputFiles", {"nodeId": node_id, "files": [str(file_path)]})


def _wait(cdp: MinimalCDPClient, expr: str, timeout: float = 12.0, desc: str = "") -> None:
    try:
        wait_for_condition(cdp, expr, timeout)
    except Exception as exc:
        raise RuntimeError(f"等待超时（{desc or expr[:60]}）: {exc}") from exc


def _mcp_call(base_url: str, tool_name: str, arguments: dict[str, Any]) -> Any:
    resp = _http_json(
        base_url,
        "/mcp",
        "POST",
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments},
        },
    )
    if "error" in resp:
        raise RuntimeError(f"MCP 调用失败 {tool_name}: {resp['error']}")
    res = resp.get("result", {})
    if res.get("isError"):
        raise RuntimeError(f"MCP 工具执行出错 {tool_name}: {res}")
    return res


def _seed_sandbox_data(base_url: str, sandbox_root: Path) -> Path:
    """在隔离沙箱内通过标准 MCP 工具构建多级嵌套目录数据库、示范表、初始数据与演示本地 CSV 文件。"""
    # 1. 创建多级嵌套目录（体现 1/2/3/4 级目录树递减字号层次）
    _mcp_call(base_url, "rtdb_create_directory", {"workspace": ".", "name": "华北电网"})
    _mcp_call(base_url, "rtdb_create_directory", {"workspace": "华北电网", "name": "秦岭变电站"})
    _mcp_call(base_url, "rtdb_create_directory", {"workspace": "华北电网/秦岭变电站", "name": "一次设备"})
    _mcp_call(base_url, "rtdb_create_directory", {"workspace": "华北电网/秦岭变电站", "name": "二次保护"})
    _mcp_call(base_url, "rtdb_create_directory", {"workspace": ".", "name": "华东新能源"})
    _mcp_call(base_url, "rtdb_create_directory", {"workspace": "华东新能源", "name": "风电集控"})

    # 2. 在各级子目录创建真实 RTDB 数据库
    _mcp_call(base_url, "rtdb_create_database", {
        "workspace": "华北电网/秦岭变电站/一次设备",
        "name": "qinling_primary",
        "chn_name": "秦岭一次设备主库",
        "first_table": "transformer_info",
    })
    _mcp_call(base_url, "rtdb_create_database", {
        "workspace": "华北电网/秦岭变电站/二次保护",
        "name": "qinling_relay",
        "chn_name": "继电保护定值库",
        "first_table": "relay_settings",
    })
    _mcp_call(base_url, "rtdb_create_database", {
        "workspace": "华北电网/秦岭变电站",
        "name": "qinling_rtdb",
        "chn_name": "秦岭变电站实时主库",
        "first_table": "station_overview",
    })
    _mcp_call(base_url, "rtdb_create_database", {
        "workspace": "华东新能源/风电集控",
        "name": "wind_farm_scada",
        "chn_name": "海上风电集控库",
        "first_table": "turbine_rt",
    })

    # 3. 在根目录创建主示范库（含两张带中文字段名的完整示范表）
    def _col(eng: str, chn: str, dtype: str, pk: bool = False) -> dict[str, Any]:
        disp_map = {"int": "整数", "str": "文本", "double": "浮点数"}
        return {
            "eng_name": eng,
            "chn_name": chn,
            "primary_key": pk,
            "data_type": dtype,
            "disp_type": disp_map[dtype],
            "disp_menu": "",
        }

    telemetry_def = {
        "head": {"eng_name": "substation_telemetry", "chn_name": "主变遥测实时表"},
        "columns": [
            _col("id", "序号", "int", pk=True),
            _col("station_name", "变电站", "str"),
            _col("device_name", "主变设备", "str"),
            _col("voltage_kv", "电压(kV)", "double"),
            _col("active_power", "有功功率(MW)", "double"),
            _col("oil_temp", "顶层油温(℃)", "double"),
            _col("alarm_limit", "告警阈值(℃)", "double"),
            _col("status", "运行状态", "str"),
        ],
    }
    feeder_def = {
        "head": {"eng_name": "feeder_load_daily", "chn_name": "馈线日负荷统计表"},
        "columns": [
            _col("id", "编号", "int", pk=True),
            _col("feeder_name", "馈线名称", "str"),
            _col("peak_mw", "最大负荷(MW)", "double"),
            _col("valley_mw", "最小负荷(MW)", "double"),
        ],
    }
    _mcp_call(base_url, "rtdb_create_database", {
        "workspace": ".",
        "name": "demo_grid_main",
        "chn_name": "电网综合示范库",
        "tables": [telemetry_def, feeder_def],
    })

    rows = [
        {"id": 1, "station_name": "秦岭变电站", "device_name": "1号主变", "voltage_kv": 221.1, "active_power": 132.4, "oil_temp": 62.1, "alarm_limit": 85.0, "status": "正常运行"},
        {"id": 2, "station_name": "秦岭变电站", "device_name": "2号主变", "voltage_kv": 220.4, "active_power": 148.6, "oil_temp": 69.4, "alarm_limit": 85.0, "status": "越限告警"},
        {"id": 3, "station_name": "秦岭变电站", "device_name": "3号主变", "voltage_kv": 219.8, "active_power": 118.2, "oil_temp": 58.3, "alarm_limit": 85.0, "status": "正常运行"},
        {"id": 4, "station_name": "渭南变电站", "device_name": "4号主变", "voltage_kv": 110.5, "active_power": 86.5, "oil_temp": 51.2, "alarm_limit": 80.0, "status": "正常运行"},
        {"id": 5, "station_name": "渭南变电站", "device_name": "5号主变", "voltage_kv": 110.2, "active_power": 94.1, "oil_temp": 54.8, "alarm_limit": 80.0, "status": "正常运行"},
        {"id": 6, "station_name": "汉中变电站", "device_name": "6号主变", "voltage_kv": 222.0, "active_power": 124.8, "oil_temp": 60.5, "alarm_limit": 85.0, "status": "正常运行"},
        {"id": 7, "station_name": "汉中变电站", "device_name": "7号主变", "voltage_kv": 221.5, "active_power": 109.3, "oil_temp": 56.9, "alarm_limit": 85.0, "status": "正常运行"},
        {"id": 8, "station_name": "宝鸡变电站", "device_name": "8号主变", "voltage_kv": 220.9, "active_power": 139.0, "oil_temp": 64.2, "alarm_limit": 85.0, "status": "重载关注"},
    ]
    _mcp_call(base_url, "rtdb_insert_rows", {
        "workspace": ".",
        "database": "demo_grid_main.db",
        "table": "substation_telemetry",
        "rows": rows,
    })
    _mcp_call(base_url, "rtdb_insert_rows", {
        "workspace": ".",
        "database": "demo_grid_main.db",
        "table": "feeder_load_daily",
        "rows": [
            {"id": 1, "feeder_name": "110kV秦渭Ⅰ线", "peak_mw": 48.2, "valley_mw": 19.6},
            {"id": 2, "feeder_name": "110kV秦渭Ⅱ线", "peak_mw": 51.7, "valley_mw": 21.3},
        ],
    })

    # 准备一份本地 CSV 文件用于 4.2 免导入直接编辑与 5.2 数据导入演示
    csv_file = sandbox_root / "qinling_shift_log.csv"
    csv_file.write_text(
        "序号,时段,变电站,母线电压kV,主变负荷MW,值班复核\n"
        "1,08:00,秦岭变电站,221.2,126.4,正常\n"
        "2,10:00,秦岭变电站,220.8,138.9,正常\n"
        "3,12:00,秦岭变电站,220.1,148.6,重载预警\n"
        "4,14:00,秦岭变电站,220.5,142.1,关注\n"
        "5,16:00,秦岭变电站,221.0,131.5,正常\n"
        "6,18:00,秦岭变电站,221.4,129.0,正常\n",
        encoding="utf-8-sig",
    )
    return csv_file


# ---------------------------------------------------------------------------
# 主抓图流程
# ---------------------------------------------------------------------------

def run_capture() -> None:
    browser = find_chromium_binary()
    if browser is None:
        raise RuntimeError("未找到本机 Edge 或 Chrome 浏览器")

    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    sandbox_root = Path(tempfile.mkdtemp(prefix="rtdb-extra-shot-sandbox-"))
    profile_dir = Path(tempfile.mkdtemp(prefix="rtdb-extra-shot-chrome-"))
    web_port = pick_free_port()
    debug_port = pick_free_port()

    mock_state = MockDeepSeekState()
    mock_srv, mock_base_url = start_mock_deepseek_server(mock_state)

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

    cdp: MinimalCDPClient | None = None
    try:
        csv_file = _seed_sandbox_data(base_url, sandbox_root)

        ws_url = None
        for _ in range(60):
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
        cdp.call("DOM.enable")
        cdp.call(
            "Emulation.setDeviceMetricsOverride",
            {"width": 1200, "height": 720, "deviceScaleFactor": 1.25, "mobile": False},
        )

        # 打开主界面并直接定位到示范主库
        cdp.call("Page.navigate", {"url": f"{base_url}/?workspace=.&database=demo_grid_main.db"})
        _wait(
            cdp,
            "document.querySelectorAll('#data-grid tbody tr').length >= 6",
            timeout=15.0,
            desc="等待主表数据加载",
        )
        # 切换为高对比度的亮色「清爽工程白」并默认收起底部曲线面板，让主表格饱满呈现
        cdp.eval_js("""(() => {
          const sel = document.getElementById('theme-select');
          if (sel) { sel.value = 'light'; sel.dispatchEvent(new Event('change', { bubbles: true })); }
          const bp = document.getElementById('bottom-panel');
          if (bp && !bp.hidden && bp.offsetHeight > 40) {
            document.getElementById('toggle-bottom')?.click();
          }
        })()""")
        time.sleep(0.35)
        _hide_toast(cdp)

        # ===================================================================
        # 图 1：03_db_switcher.jpg（刷新：多级目录树分级字号与新建/上传入口）
        # ===================================================================
        cdp.eval_js("document.getElementById('app-title')?.dispatchEvent(new MouseEvent('dblclick', { bubbles: true }))")
        _wait(
            cdp,
            "(() => { const d = document.getElementById('database-file-dialog'); return d && d.open; })()",
            timeout=10.0,
            desc="等待选择/新建数据库弹窗打开",
        )
        time.sleep(0.3)
        # 展开目录树 popover 选择器
        cdp.eval_js("""(() => {
          const pk = document.getElementById('workspace-picker');
          if (pk && typeof pk.showPopover === 'function') {
            try { pk.showPopover(); } catch (e) {}
          }
          if (!pk || !pk.matches(':popover-open')) {
            document.getElementById('workspace-picker-trigger')?.click();
          }
        })()""")
        _wait(
            cdp,
            "document.querySelectorAll('#workspace-tree button.workspace-folder').length >= 1",
            timeout=10.0,
            desc="等待多级目录树加载",
        )
        # 逐层展开所有折叠目录，同时确保 popover 始终保持打开呈现多级递减字号层次
        for _ in range(6):
            expanded = cdp.eval_js("""(() => {
              const pk = document.getElementById('workspace-picker');
              if (pk && !pk.matches(':popover-open') && typeof pk.showPopover === 'function') {
                try { pk.showPopover(); } catch (e) {}
              }
              const btns = [...document.querySelectorAll('#workspace-tree button.workspace-folder[aria-expanded="false"]')];
              if (!btns.length) return 0;
              btns[0].click();
              return btns.length;
            })()""")
            if not expanded:
                break
            time.sleep(0.35)
        cdp.eval_js("""(() => {
          const pk = document.getElementById('workspace-picker');
          if (pk && !pk.matches(':popover-open') && typeof pk.showPopover === 'function') {
            try { pk.showPopover(); } catch (e) {}
          }
        })()""")
        time.sleep(0.4)
        _shot(cdp, "03_db_switcher.jpg")
        cdp.eval_js("document.getElementById('database-file-dialog')?.close()")
        time.sleep(0.25)

        # ===================================================================
        # 图 2：12_grid_browse_filter.jpg（5.1 表格浏览、列排序、快捷筛选与选区统计）
        # ===================================================================
        cdp.eval_js("""(() => {
          const f = document.getElementById('filter-field');
          if (f) {
            f.value = 'active_power';
            f.dispatchEvent(new Event('change', { bubbles: true }));
          }
        })()""")
        time.sleep(0.2)
        cdp.eval_js("""(() => {
          const op = document.getElementById('filter-op');
          const val = document.getElementById('filter-value');
          if (op) { op.value = '>='; op.dispatchEvent(new Event('change', { bubbles: true })); }
          if (val) { val.value = '100'; val.dispatchEvent(new Event('input', { bubbles: true })); }
          document.getElementById('apply-quick-filter')?.click();
        })()""")
        time.sleep(0.55)
        # 使用前端原生选区 API 框选前 3 行有功功率单元格，触发底部选中区域统计汇总
        cdp.eval_js("""(() => {
          if (typeof selectGridCells === 'function') {
            selectGridCells(0, 4, 2, 4);
          }
        })()""")
        time.sleep(0.25)
        _hide_toast(cdp)
        _shot(cdp, "12_grid_browse_filter.jpg")
        # 恢复筛选
        cdp.eval_js("document.getElementById('reset-quick-filter')?.click()")
        time.sleep(0.55)

        # ===================================================================
        # 图 3：13_batch_edit_draft.jpg（5.2 单元格改数脏标记 + 批量修改弹窗）
        # ===================================================================
        # 框选前 3 行，启用并点击「批量修改」弹窗
        cdp.eval_js("""(() => {
          if (typeof selectGridCells === 'function') {
            selectGridCells(0, 5, 2, 5);
          }
          if (typeof updateRecordsToolbar === 'function') updateRecordsToolbar();
          setTimeout(() => document.getElementById('btn-batch-edit')?.click(), 120);
        })()""")
        _wait(
            cdp,
            "(() => { const d = document.getElementById('row-dialog'); return d && d.open; })()",
            timeout=8.0,
            desc="等待批量修改弹窗打开",
        )
        # 添加两个待批量修改字段，清晰呈现批量改数配置界面
        cdp.eval_js("""(() => {
          const sel = document.getElementById('batch-field-select');
          const addBtn = document.getElementById('batch-add-field');
          if (sel && addBtn) {
            for (const name of ['alarm_limit', 'status']) {
              const opt = [...sel.options].find(o => o.value === name);
              if (opt) { sel.value = name; addBtn.click(); }
            }
            const inputs = [...document.querySelectorAll('#batch-fields-list input')];
            if (inputs[0]) { inputs[0].value = '90.0'; inputs[0].dispatchEvent(new Event('input', { bubbles: true })); }
            if (inputs[1]) { inputs[1].value = '迎峰度夏监控'; inputs[1].dispatchEvent(new Event('input', { bubbles: true })); }
          }
        })()""")
        _shot(cdp, "13_batch_edit_draft.jpg")
        cdp.eval_js("document.getElementById('row-dialog')?.close()")
        time.sleep(0.25)

        # ===================================================================
        # 图 4：13b_import_data_dialog.jpg（5.2 数据导入弹窗：E / CSV / Excel）
        # ===================================================================
        cdp.eval_js("document.getElementById('btn-import-data')?.click()")
        _wait(
            cdp,
            "(() => { const d = document.getElementById('import-dialog'); return d && d.open; })()",
            timeout=8.0,
            desc="等待导入数据弹窗打开",
        )
        _set_file_input(cdp, "#import-file", csv_file)
        time.sleep(0.55)
        _shot(cdp, "13b_import_data_dialog.jpg")
        cdp.eval_js("document.getElementById('import-dialog')?.close()")
        time.sleep(0.25)

        # ===================================================================
        # 图 5：05_interactive_chart.jpg（6.2 双轴交互曲线与图上改数联动）
        # ===================================================================
        cdp.eval_js("""(() => {
          const bp = document.getElementById('bottom-panel');
          if (!bp || bp.hidden || bp.offsetHeight < 40) {
            document.getElementById('toggle-bottom')?.click();
          }
          document.getElementById('nav-chart')?.click();
        })()""")
        time.sleep(0.45)
        # 切换为「按列成曲线」，X 轴选主变设备，点「一键绘制数值列」并保留两条不同量纲曲线构成清晰双轴图
        cdp.eval_js("""(() => {
          const modeSel = document.getElementById('chart-mode');
          if (modeSel) { modeSel.value = 'column'; modeSel.dispatchEvent(new Event('change', { bubbles: true })); }
          const xSel = document.getElementById('chart-x');
          if (xSel) {
            const opt = [...xSel.options].find(o => o.value === 'device_name');
            if (opt) { xSel.value = 'device_name'; xSel.dispatchEvent(new Event('change', { bubbles: true })); }
          }
          const checks = [...document.querySelectorAll('#chart-fields input[type="checkbox"]')];
          checks.forEach(cb => {
            const want = cb.value === 'active_power' || cb.value === 'oil_temp' || cb.value === 'voltage_kv';
            if (cb.checked !== want) cb.click();
          });
          const btn = [...document.querySelectorAll('#chart-empty button, #tab-chart button')].find(b => (b.textContent || '').includes('一键绘制'));
          if (btn && !btn.hidden) btn.click();
        })()""")
        time.sleep(0.6)
        _hide_toast(cdp)
        _shot(cdp, "05_interactive_chart.jpg")
        # 收起底部面板保持清爽
        cdp.eval_js("document.getElementById('toggle-bottom')?.click()")
        time.sleep(0.25)

        # ===================================================================
        # 图 6：11_local_file_session.jpg（4.2 本地 CSV/E 文件免导入直接编辑）
        # ===================================================================
        _set_file_input(cdp, "#local-efile-input", csv_file)
        _wait(
            cdp,
            "(() => { const b = document.getElementById('save-local-efile'); return b && !b.hidden && document.querySelectorAll('#data-grid tbody tr').length >= 4; })()",
            timeout=10.0,
            desc="等待本地文件会话加载",
        )
        # 在本地文件表格中直接双击修改一格，呈现绿色「保存文件」按钮与脏标记
        cdp.eval_js("""(() => {
          const cells = [...document.querySelectorAll('#data-grid tbody td[data-cell-field]')];
          const target = cells.find(c => (c.textContent || '').includes('148.6')) || cells[4];
          if (target) {
            target.dispatchEvent(new MouseEvent('dblclick', { bubbles: true }));
            setTimeout(() => {
              const inp = target.querySelector('input');
              if (inp) {
                inp.value = '150.2';
                inp.dispatchEvent(new Event('input', { bubbles: true }));
                inp.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
              }
            }, 100);
          }
        })()""")
        time.sleep(0.45)
        _hide_toast(cdp)
        _shot(cdp, "11_local_file_session.jpg")
        # 退出本地文件会话回到数据库模式
        cdp.eval_js("""(() => {
          window.confirm = () => true;
          document.getElementById('close-local-efile')?.click();
        })()""")
        time.sleep(0.35)
        # 若弹出了确认框则点确认
        cdp.eval_js("""(() => {
          const d = document.getElementById('confirm-dialog');
          if (d && d.open) document.getElementById('confirm-action')?.click();
        })()""")
        _wait(
            cdp,
            "(() => { const b = document.getElementById('save-local-efile'); return !b || b.hidden; })()",
            timeout=10.0,
            desc="等待退出本地文件会话",
        )
        time.sleep(0.35)

        # ===================================================================
        # 图 7：14_ops_tasks_snapshot.jpg（7.2 整库快照创建与管理弹窗）
        # ===================================================================
        cdp.eval_js("document.getElementById('nav-ops')?.click()")
        time.sleep(0.45)
        cdp.eval_js("document.getElementById('ops-open-snapshots')?.click()")
        _wait(
            cdp,
            "(() => { const d = document.getElementById('database-snapshots-dialog'); return d && d.open; })()",
            timeout=8.0,
            desc="等待快照弹窗打开",
        )
        # 真实点击创建一个整库快照，呈现快照条目与还原入口
        cdp.eval_js("document.getElementById('snapshot-create')?.click()")
        _wait(
            cdp,
            "document.querySelectorAll('#snapshot-list tbody tr, #snapshot-list .snapshot-row, #snapshot-list tr').length >= 1 && !(document.getElementById('snapshot-list')?.textContent || '').includes('暂无')",
            timeout=10.0,
            desc="等待快照创建完成",
        )
        time.sleep(0.35)
        _shot(cdp, "14_ops_tasks_snapshot.jpg")
        cdp.eval_js("document.getElementById('database-snapshots-dialog')?.close()")
        time.sleep(0.25)

        # ===================================================================
        # 图 8：14b_storage_receipts.jpg（7.2 存储空间清理与维护弹窗）
        # ===================================================================
        cdp.eval_js("document.getElementById('ops-open-storage')?.click()")
        _wait(
            cdp,
            "(() => { const d = document.getElementById('storage-maintenance-dialog'); return d && d.open; })()",
            timeout=8.0,
            desc="等待存储维护弹窗打开",
        )
        time.sleep(0.45)
        _shot(cdp, "14b_storage_receipts.jpg")
        cdp.eval_js("document.getElementById('storage-maintenance-dialog')?.close()")
        time.sleep(0.25)

        # 切回数据视图
        cdp.eval_js("document.getElementById('nav-data')?.click()")
        time.sleep(0.35)

        # ===================================================================
        # 图 9：15_shortcuts_modal.jpg（8.2 常用快捷键速查弹窗）
        # ===================================================================
        cdp.eval_js("document.getElementById('open-shortcuts')?.click()")
        _wait(
            cdp,
            "(() => { const d = document.getElementById('shortcuts-dialog'); return d && d.open; })()",
            timeout=6.0,
            desc="等待快捷键弹窗打开",
        )
        _shot(cdp, "15_shortcuts_modal.jpg")
        cdp.eval_js("document.getElementById('shortcuts-dialog')?.close()")
        time.sleep(0.25)

        # ===================================================================
        # 图 10~15：AI 助手工作台 6 张核心实景截图（10.4 + 示例教学 7）
        # ===================================================================
        # 先通过 API 配置本地 Mock DeepSeek 端点与演示 Key，确保前端所有交互走真实 SSE
        _http_json(
            base_url,
            "/api/ai/config",
            "PUT",
            {
                "api_key": "sk-deepseek-demo-9824f1a2c3d4e5f6a7b8",
                "base_url": mock_base_url,
                "model": "deepseek-chat",
                "permission_mode": "supervised",
                "max_steps": 8,
                "temperature": 0.2,
            },
        )

        # 打开 AI 助手工作台浮动窗（<section id="ai-assistant-dialog" hidden>）
        cdp.eval_js("document.getElementById('open-ai-assistant')?.click()")
        _wait(
            cdp,
            "(() => { const d = document.getElementById('ai-assistant-dialog'); return d && !d.hidden; })()",
            timeout=8.0,
            desc="等待 AI 助手工作台打开",
        )
        time.sleep(0.4)

        # 图 11：18_ai_config_drawer.jpg（先拍配置抽屉 + 点击测试连通）
        cdp.eval_js("document.getElementById('ai-toggle-config')?.click()")
        time.sleep(0.25)
        cdp.eval_js("document.getElementById('ai-cfg-test')?.click()")
        _wait(
            cdp,
            "(() => { const fb = document.getElementById('ai-cfg-feedback'); return fb && (fb.textContent || '').length > 4 && !(fb.textContent || '').includes('测试中'); })()",
            timeout=10.0,
            desc="等待 AI 配置连通测试完成",
        )
        _shot(cdp, "18_ai_config_drawer.jpg")
        # 收起配置抽屉
        cdp.eval_js("document.getElementById('ai-toggle-config')?.click()")
        time.sleep(0.25)

        # 发送第 1 条只读诊断指令，生成完整分析报告与 SQL 代码块
        cdp.eval_js("""(() => {
          const inp = document.getElementById('ai-prompt-input');
          inp.value = '分析当前主变遥测表的负荷与油温分布，给出重载排查 SQL';
          inp.dispatchEvent(new Event('input', { bubbles: true }));
          document.getElementById('ai-send-btn')?.click();
        })()""")
        _wait(
            cdp,
            "(() => { const st = document.querySelectorAll('#ai-sb-list .ai-sb-item').length >= 1 && !document.getElementById('ai-send-btn')?.textContent.includes('排队') && (document.getElementById('ai-messages')?.textContent || '').includes('诊断报告'); return st; })()",
            timeout=15.0,
            desc="等待第 1 条 AI 诊断完成",
        )
        time.sleep(0.35)

        # 图 10：17_ai_workbench_overview.jpg（AI 工作台全景：浮动窗、左侧历史栏、过程日志、右下缩放手柄、主题跟随）
        _shot(cdp, "17_ai_workbench_overview.jpg")

        # 图 14：21_ai_result_split_view.jpg（调整窗口至宽屏并切换「分屏」视图：左侧日志 + 右侧独立结果渲染页与 SQL 按钮）
        cdp.eval_js("""(() => {
          const dlg = document.getElementById('ai-assistant-dialog');
          if (dlg) {
            dlg.style.width = '1120px';
            dlg.style.height = '660px';
            dlg.style.left = '40px';
            dlg.style.top = '30px';
          }
          document.getElementById('ai-tab-split')?.click();
        })()""")
        time.sleep(0.4)
        _shot(cdp, "21_ai_result_split_view.jpg")

        # 切回「日志」视图并恢复标准窗口尺寸
        cdp.eval_js("""(() => {
          const dlg = document.getElementById('ai-assistant-dialog');
          if (dlg) {
            dlg.style.width = '920px';
            dlg.style.height = '640px';
            dlg.style.left = '140px';
            dlg.style.top = '40px';
          }
          document.getElementById('ai-tab-log')?.click();
        })()""")
        time.sleep(0.25)

        # 图 13：20_ai_approval_card.jpg（在 supervised 模式下发起写操作，真实触发 HITL 人工审批卡片）
        cdp.eval_js("""(() => {
          const inp = document.getElementById('ai-prompt-input');
          inp.value = '将 2 号主变的告警阈值调高至 92.5℃ 并更新状态为已调优';
          inp.dispatchEvent(new Event('input', { bubbles: true }));
          document.getElementById('ai-send-btn')?.click();
        })()""")
        _wait(
            cdp,
            "document.querySelectorAll('#ai-messages .ai-approval-card').length >= 1",
            timeout=15.0,
            desc="等待 HITL 审批卡片出现",
        )
        # 滚动消息区到底部确保审批卡片居中清晰
        cdp.eval_js("""(() => {
          const m = document.getElementById('ai-messages');
          if (m) m.scrollTop = m.scrollHeight;
        })()""")
        time.sleep(0.35)
        _shot(cdp, "20_ai_approval_card.jpg")

        # 点击「批准执行」让该审批卡片闭环完成，便于后续历史记录有完整多条条目
        cdp.eval_js("""(() => {
          const btn = document.querySelector('#ai-messages .ai-approval-card button[data-approve="true"], #ai-messages .ai-approval-card .ai-btn-approve');
          if (btn) btn.click();
          else {
            const b2 = [...document.querySelectorAll('#ai-messages .ai-approval-card button')].find(b => (b.textContent || '').includes('批准'));
            if (b2) b2.click();
          }
        })()""")
        _wait(
            cdp,
            "(document.getElementById('ai-messages')?.textContent || '').includes('人工审批结果')",
            timeout=15.0,
            desc="等待审批批准并执行完成",
        )
        time.sleep(0.3)

        # 图 12：19_ai_queue_and_steer.jpg（运行中排队多条指令 + 插入修正 Steer）
        mock_state.hold_slow_run.clear()
        mock_state.slow_started.clear()
        cdp.eval_js("""(() => {
          const inp = document.getElementById('ai-prompt-input');
          inp.value = '执行秦岭变电站主变全景巡检并输出负荷排行';
          inp.dispatchEvent(new Event('input', { bubbles: true }));
          document.getElementById('ai-send-btn')?.click();
        })()""")
        # 等待慢速任务进入流式运行阶段
        assert mock_state.slow_started.wait(timeout=12.0), "慢速巡检任务未启动"
        time.sleep(0.25)

        # 连续排队 3 条后续指令
        for q_text in (
            "重点标出油温超过 65℃ 的越限设备并附排查 SQL",
            "按变电站统计平均有功功率与最高油温",
            "生成近 24 小时馈线负荷峰值对比摘要",
        ):
            cdp.eval_js(f"""(() => {{
              const inp = document.getElementById('ai-prompt-input');
              inp.value = {json.dumps(q_text, ensure_ascii=False)};
              inp.dispatchEvent(new Event('input', {{ bubbles: true }}));
              document.getElementById('ai-send-btn')?.click();
            }})()""")
            time.sleep(0.15)

        _wait(
            cdp,
            "document.querySelectorAll('#ai-queue-list .ai-queue-item').length === 3",
            timeout=8.0,
            desc="等待 3 条指令进入等候序列",
        )

        # 点击第 1 条排队指令的「插入当前（Steer）」按钮，实时注入当前运行！
        cdp.eval_js("""(() => {
          const btn = document.querySelector('#ai-queue-list .ai-queue-item button[data-q-act="inject"]');
          if (btn) btn.click();
        })()""")
        _wait(
            cdp,
            "document.querySelectorAll('#ai-queue-list .ai-queue-item').length === 2 && (document.getElementById('ai-messages')?.textContent || '').includes('油温超过 65')",
            timeout=10.0,
            desc="等待 Steer 注入生效并保留剩余 2 条队列",
        )
        cdp.eval_js("""(() => {
          const m = document.getElementById('ai-messages');
          if (m) m.scrollTop = m.scrollHeight;
        })()""")
        time.sleep(0.3)
        _shot(cdp, "19_ai_queue_and_steer.jpg")

        # 先清空剩余 2 条队列再放行慢速任务，免得触发额外轮次
        cdp.eval_js("""(() => {
          for (let i = 0; i < 3; i++) {
            const btn = document.querySelector('#ai-queue-list .ai-queue-item button[data-q-act="del"]');
            if (btn) btn.click();
          }
        })()""")
        mock_state.hold_slow_run.set()
        _wait(
            cdp,
            "(document.getElementById('ai-messages')?.textContent || '').includes('全景巡检简报')",
            timeout=15.0,
            desc="等待慢速巡检完成",
        )
        time.sleep(0.3)

        # 图 15：22_ai_history_manage.jpg（左侧历史关键词搜索高亮 + 删除二次确认弹窗）
        cdp.eval_js("""(() => {
          const s = document.getElementById('ai-sb-search');
          if (s) {
            s.value = '主变';
            s.dispatchEvent(new Event('input', { bubbles: true }));
          }
        })()""")
        time.sleep(0.3)
        # 对第一条历史触发右键菜单，展示「填入输入框 / 删除本条 / 删除当前筛选 / 清空全部」
        cdp.eval_js("""(() => {
          const item = document.querySelector('#ai-sb-list .ai-sb-item');
          if (item) {
            const rect = item.getBoundingClientRect();
            item.dispatchEvent(new MouseEvent('contextmenu', {
              bubbles: true,
              cancelable: true,
              clientX: Math.round(rect.left + 80),
              clientY: Math.round(rect.top + 28),
            }));
          }
        })()""")
        time.sleep(0.3)
        _shot(cdp, "22_ai_history_manage.jpg")
        cdp.eval_js("document.getElementById('ai-close-btn')?.click()")
        time.sleep(0.2)

        # ===================================================================
        # 图 16：16_mcp_discovery.jpg（10.3 MCP 服务发现与 25 项工具清单实景）
        # ===================================================================
        mcp_meta = _http_json(base_url, "/mcp")
        mcp_tools_resp = _http_json(
            base_url,
            "/mcp",
            "POST",
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        )
        tools = mcp_tools_resp.get("result", {}).get("tools", [])
        destructive_tools = [t for t in tools if (t.get("annotations") or {}).get("destructiveHint")]
        readonly_tools = [t for t in tools if (t.get("annotations") or {}).get("readOnlyHint")]
        write_tools = [t for t in tools if t not in destructive_tools and t not in readonly_tools]

        # 在浏览器中渲染真实 GET /mcp + tools/list 结果面板（清晰工程样式，绝不超宽）
        render_js = f"""(() => {{
          const meta = {json.dumps(mcp_meta, ensure_ascii=False)};
          const ro = {json.dumps([t['name'] for t in readonly_tools], ensure_ascii=False)};
          const wr = {json.dumps([t['name'] for t in write_tools], ensure_ascii=False)};
          const ds = {json.dumps([t['name'] for t in destructive_tools], ensure_ascii=False)};
          document.body.innerHTML = `
            <div style="font-family: 'Segoe UI', 'Microsoft YaHei', sans-serif; background: #f8fafc; color: #0f172a; min-height: 100vh; padding: 20px 26px; box-sizing: border-box;">
              <div style="display:flex; align-items:center; justify-content:space-between; border-bottom:2px solid #2563eb; padding-bottom:10px; margin-bottom:14px;">
                <div>
                  <div style="font-size:19px; font-weight:800; color:#0f172a;">RTDB MCP Streamable HTTP 服务端发现面板</div>
                  <div style="font-size:12.5px; color:#475569; margin-top:2px;">GET ${{location.origin}}/mcp &nbsp;|&nbsp; POST ${{location.origin}}/mcp (JSON-RPC 2.0)</div>
                </div>
                <div style="display:flex; gap:8px;">
                  <span style="padding:4px 10px; border-radius:999px; background:#dbeafe; color:#1d4ed8; font-size:12px; font-weight:700;">协议 ${{meta.protocolVersion || '2025-03-26'}}</span>
                  <span style="padding:4px 10px; border-radius:999px; background:#dcfce7; color:#166534; font-size:12px; font-weight:700;">共 ${{ro.length + wr.length + ds.length}} 项工具</span>
                  <span style="padding:4px 10px; border-radius:999px; background:#fee2e2; color:#b91c1c; font-size:12px; font-weight:700;">高危标注 ${{ds.length}} 项</span>
                </div>
              </div>
              <div style="display:grid; grid-template-columns: 1.05fr 1.25fr; gap:14px;">
                <div style="background:#ffffff; border:1px solid #cbd5e1; border-radius:10px; padding:12px 14px;">
                  <div style="font-size:13px; font-weight:700; color:#1e3a8a; margin-bottom:8px;">GET /mcp 实时响应（服务端元数据）</div>
                  <pre style="margin:0; font-family:Consolas, monospace; font-size:11.5px; line-height:1.52; background:#0f172a; color:#e2e8f0; padding:12px; border-radius:8px; overflow:hidden; white-space:pre-wrap; word-break:break-all;">${{JSON.stringify(meta, null, 2)}}</pre>
                </div>
                <div style="display:flex; flex-direction:column; gap:10px;">
                  <div style="background:#ffffff; border:1px solid #cbd5e1; border-radius:10px; padding:11px 13px;">
                    <div style="font-size:12.5px; font-weight:700; color:#166534; margin-bottom:6px;">只读查询与诊断工具（${{ro.length}} 项 · readOnlyHint=true）</div>
                    <div style="display:flex; flex-wrap:wrap; gap:6px;">
                      ${{ro.map(n => `<code style="padding:2px 7px; border-radius:5px; background:#f0fdf4; border:1px solid #bbf7d0; color:#166534; font-size:11.5px;">${{n}}</code>`).join('')}}
                    </div>
                  </div>
                  <div style="background:#ffffff; border:1px solid #cbd5e1; border-radius:10px; padding:11px 13px;">
                    <div style="font-size:12.5px; font-weight:700; color:#1d4ed8; margin-bottom:6px;">常规写入与建模工具（${{wr.length}} 项 · 受人工审批控制）</div>
                    <div style="display:flex; flex-wrap:wrap; gap:6px;">
                      ${{wr.map(n => `<code style="padding:2px 7px; border-radius:5px; background:#eff6ff; border:1px solid #bfdbfe; color:#1d4ed8; font-size:11.5px;">${{n}}</code>`).join('')}}
                    </div>
                  </div>
                  <div style="background:#ffffff; border:1px solid #fecaca; border-radius:10px; padding:11px 13px;">
                    <div style="font-size:12.5px; font-weight:700; color:#b91c1c; margin-bottom:6px;">高危写入标注工具（${{ds.length}} 项 · destructiveHint=true，始终强制审批）</div>
                    <div style="display:flex; flex-wrap:wrap; gap:6px;">
                      ${{ds.map(n => `<code style="padding:2px 7px; border-radius:5px; background:#fef2f2; border:1px solid #fecaca; color:#b91c1c; font-size:11.5px; font-weight:700;">${{n}}</code>`).join('')}}
                    </div>
                  </div>
                </div>
              </div>
            </div>
          `;
        }})()"""
        cdp.eval_js(render_js)
        time.sleep(0.3)
        _shot(cdp, "16_mcp_discovery.jpg")

        print("ALL 16 EXTRA SCREENSHOTS CAPTURED SUCCESSFULLY.")
    finally:
        mock_state.hold_slow_run.set()
        if cdp is not None:
            try:
                cdp.close()
            except Exception:
                pass
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        try:
            server.shutdown()
            server.server_close()
        except Exception:
            pass
        try:
            mock_srv.shutdown()
            mock_srv.server_close()
        except Exception:
            pass
        shutil.rmtree(sandbox_root, ignore_errors=True)
        shutil.rmtree(profile_dir, ignore_errors=True)


if __name__ == "__main__":
    run_capture()
