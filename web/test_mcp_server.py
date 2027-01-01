"""RTDB MCP 服务全量测试：覆盖 Streamable HTTP (/mcp, /api/mcp)、stdio、29 个工具与只读安全模式。"""
from __future__ import annotations

import io
import json
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

from web.mcp_server import create_standalone_mcp_server, serve_stdio
from web.sqlite_server import create_sqlite_server


def _post_mcp(url: str, payload: dict, *, session_id: str | None = None) -> tuple[int, dict, str | None]:
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if session_id:
        headers["Mcp-Session-Id"] = session_id
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        sid = resp.headers.get("Mcp-Session-Id")
        raw = resp.read()
        body = json.loads(raw.decode("utf-8")) if raw else {}
        return resp.status, body, sid


def _tool_result_data(rpc_response: dict) -> tuple[bool, dict]:
    result = rpc_response["result"]
    is_err = bool(result.get("isError"))
    text = result["content"][0]["text"]
    return is_err, json.loads(text)


class RTDBMCPServerTests(unittest.TestCase):
    def test_streamable_http_full_lifecycle_on_both_endpoints(self) -> None:
        with tempfile.TemporaryDirectory(prefix="rtdb-mcp-http-") as tmp:
            server = create_sqlite_server("127.0.0.1", 0, workspace_dir=Path(tmp))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            host, port = server.server_address
            base = f"http://{host}:{port}"
            try:
                # 1) GET /mcp 与 /api/mcp 元信息均应返回 200 及高危工具清单
                for ep in ("/mcp", "/api/mcp"):
                    with urllib.request.urlopen(base + ep, timeout=10) as resp:
                        self.assertEqual(resp.status, 200)
                        info = json.loads(resp.read().decode("utf-8"))
                        self.assertEqual(info["protocol"], "mcp-streamable-http")
                        self.assertEqual(info["tools_count"], 29)
                        self.assertEqual(info["tool_prefix"], "rtdb_")
                        self.assertIn("rtdb_clear_table", info["high_risk_tools"])
                        self.assertIn("rtdb_delete_empty_table", info["high_risk_tools"])
                        self.assertIn("rtdb_execute_sql", info["high_risk_tools"])

                # 2) POST /mcp initialize + notifications/initialized + ping
                status, init_resp, sid = _post_mcp(
                    f"{base}/mcp",
                    {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
                )
                self.assertEqual(status, 200)
                self.assertTrue(sid)
                self.assertEqual(init_resp["result"]["protocolVersion"], "2025-03-26")

                status_notif, _, _ = _post_mcp(
                    f"{base}/mcp",
                    {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
                    session_id=sid,
                )
                self.assertEqual(status_notif, 202)

                status_ping, ping_resp, _ = _post_mcp(
                    f"{base}/api/mcp",
                    {"jsonrpc": "2.0", "id": 2, "method": "ping"},
                    session_id=sid,
                )
                self.assertEqual(status_ping, 200)
                self.assertEqual(ping_resp["result"], {})

                # 3) tools/list 校验全部 29 个工具前缀、风险标注与高危标记
                _, list_resp, _ = _post_mcp(
                    f"{base}/mcp",
                    {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
                    session_id=sid,
                )
                tools = list_resp["result"]["tools"]
                self.assertEqual(len(tools), 29)
                by_name = {t["name"]: t for t in tools}
                for name, t in by_name.items():
                    self.assertTrue(name.startswith("rtdb_"), name)
                    self.assertIn("riskLevel", t["annotations"])
                    self.assertTrue(t["description"].startswith("【"))
                for high_name in ("rtdb_clear_table", "rtdb_delete_empty_table", "rtdb_delete_rows", "rtdb_execute_sql", "rtdb_update_schema"):
                    self.assertEqual(by_name[high_name]["annotations"]["riskLevel"], "high_risk")
                    self.assertTrue(by_name[high_name]["annotations"]["requiresConfirmation"])
                    self.assertTrue(by_name[high_name]["description"].startswith("【高危写操作】"))

                def call_tool(req_id: int, tool: str, args: dict, *, endpoint: str = "/mcp") -> tuple[bool, dict]:
                    _, r, _ = _post_mcp(
                        base + endpoint,
                        {"jsonrpc": "2.0", "id": req_id, "method": "tools/call", "params": {"name": tool, "arguments": args}},
                        session_id=sid,
                    )
                    return _tool_result_data(r)

                # 4) 端到端业务闭环：建目录 -> 建库 -> 建表 -> 插入 -> 查询 -> SQL & EXPLAIN -> 乐观锁编辑 -> 结构预览与迁移 -> 导出 -> 校验 -> 采样点 -> 运维 & 日志 -> 清表删表
                err, d = call_tool(10, "rtdb_create_directory", {"name": "plant_a"})
                self.assertFalse(err, d)

                err, d = call_tool(11, "rtdb_create_database", {"workspace": "plant_a", "name": "ems_demo", "chn_name": "示范库"})
                self.assertFalse(err, d)

                err, d = call_tool(12, "rtdb_list_workspaces", {"only_with_databases": True})
                self.assertFalse(err, d)
                self.assertTrue(any(item["path"] == "plant_a" for item in d["directories"]))

                err, d = call_tool(13, "rtdb_create_table", {
                    "workspace": "plant_a",
                    "database": "ems_demo.db",
                    "definition": {
                        "head": {"eng_name": "devices", "chn_name": "设备表"},
                        "columns": [
                            {"eng_name": "id", "chn_name": "编号", "primary_key": True, "data_type": "int", "disp_type": "整数", "disp_menu": ""},
                            {"eng_name": "name", "chn_name": "名称", "primary_key": False, "data_type": "str", "disp_type": "文本", "disp_menu": ""},
                            {"eng_name": "power_kw", "chn_name": "功率", "primary_key": False, "data_type": "double", "disp_type": "浮点数", "disp_menu": ""},
                        ],
                    },
                })
                self.assertFalse(err, d)

                err, d = call_tool(14, "rtdb_insert_rows", {
                    "workspace": "plant_a",
                    "database": "ems_demo.db",
                    "table": "devices",
                    "rows": [
                        {"id": 1, "name": "风机1", "power_kw": 1200.5},
                        {"id": 2, "name": "风机2", "power_kw": 850.0},
                    ],
                })
                self.assertFalse(err, d)

                err, q = call_tool(15, "rtdb_query_rows", {
                    "workspace": "plant_a",
                    "database": "ems_demo.db",
                    "table": "devices",
                    "order": "id ASC",
                }, endpoint="/api/mcp")
                self.assertFalse(err, q)
                self.assertEqual(q["total"], 2)
                first_ref = q["records"][0]["ref"]

                # 乐观锁编辑
                err, e = call_tool(16, "rtdb_edit_cells", {
                    "workspace": "plant_a",
                    "database": "ems_demo.db",
                    "table": "devices",
                    "edits": [{"key": first_ref["key"], "version": first_ref["version"], "values": {"power_kw": 1500.0}}],
                })
                self.assertFalse(err, e)

                # SQL 查询 + 执行计划 + 导出
                err, sres = call_tool(17, "rtdb_execute_sql", {
                    "workspace": "plant_a",
                    "database": "ems_demo.db",
                    "table": "devices",
                    "sql": 'SELECT id, name, power_kw FROM "devices" WHERE power_kw >= 1000',
                })
                self.assertFalse(err, sres)
                self.assertEqual(len(sres["rows"]), 1)
                self.assertEqual(sres["rows"][0]["power_kw"], 1500.0)

                err, plan = call_tool(18, "rtdb_explain_sql", {
                    "workspace": "plant_a",
                    "database": "ems_demo.db",
                    "table": "devices",
                    "sql": 'SELECT * FROM "devices" WHERE name = \'风机1\'',
                })
                self.assertFalse(err, plan)
                self.assertIn("plan", plan)

                err, exp = call_tool(19, "rtdb_export_data", {
                    "workspace": "plant_a",
                    "database": "ems_demo.db",
                    "table": "devices",
                    "format": "csv",
                })
                self.assertFalse(err, exp)
                self.assertIn("power_kw", exp["text"])

                # 结构预览与迁移新增一列
                err, sc = call_tool(20, "rtdb_get_schema", {"workspace": "plant_a", "database": "ems_demo.db", "table": "devices"})
                self.assertFalse(err, sc)
                new_def = sc["definition"]
                new_def["columns"].append({
                    "eng_name": "status", "chn_name": "状态", "primary_key": False,
                    "data_type": "str", "disp_type": "下拉框", "disp_menu": "运行|停运",
                })
                err, prev = call_tool(21, "rtdb_preview_schema_change", {
                    "workspace": "plant_a", "database": "ems_demo.db", "table": "devices",
                    "definition": new_def, "version": sc["schema_version"],
                })
                self.assertFalse(err, prev)
                err, upd = call_tool(22, "rtdb_update_schema", {
                    "workspace": "plant_a", "database": "ems_demo.db", "table": "devices",
                    "definition": new_def, "version": sc["schema_version"],
                })
                self.assertFalse(err, upd)

                # 完整性检查 + 运维概览 + 审计日志
                err, chk = call_tool(23, "rtdb_check_table", {"workspace": "plant_a", "database": "ems_demo.db", "table": "devices"})
                self.assertFalse(err, chk)
                self.assertTrue(chk["ok"])

                err, ops = call_tool(24, "rtdb_ops_overview", {"workspace": "plant_a"})
                self.assertFalse(err, ops)
                self.assertGreaterEqual(len(ops["databases"]), 1)

                err, logs = call_tool(25, "rtdb_query_logs", {"workspace": "plant_a", "database": "ems_demo.db", "page_size": 20})
                self.assertFalse(err, logs)
                self.assertGreater(logs["total"], 0)

                # Resources & Prompts
                _, res_list, _ = _post_mcp(f"{base}/mcp", {"jsonrpc": "2.0", "id": 30, "method": "resources/list"}, session_id=sid)
                self.assertEqual(len(res_list["result"]["resources"]), 2)
                _, res_read, _ = _post_mcp(
                    f"{base}/mcp",
                    {"jsonrpc": "2.0", "id": 31, "method": "resources/read", "params": {"uri": "rtdb://manual"}},
                    session_id=sid,
                )
                self.assertIn("RTDB AI 调用速查", res_read["result"]["contents"][0]["text"])

                _, p_get, _ = _post_mcp(
                    f"{base}/mcp",
                    {"jsonrpc": "2.0", "id": 32, "method": "prompts/get", "params": {"name": "rtdb_inspect_database", "arguments": {"workspace": "plant_a", "database": "ems_demo.db"}}},
                    session_id=sid,
                )
                self.assertIn("ems_demo.db", p_get["result"]["messages"][0]["content"]["text"])

                # 清表 + 删除空表
                err, clr = call_tool(33, "rtdb_clear_table", {
                    "workspace": "plant_a", "database": "ems_demo.db", "table": "devices",
                    "confirm": "devices", "expected_count": 2,
                })
                self.assertFalse(err, clr)
                err, sc2 = call_tool(34, "rtdb_get_schema", {"workspace": "plant_a", "database": "ems_demo.db", "table": "devices"})
                err, drp = call_tool(35, "rtdb_delete_empty_table", {
                    "workspace": "plant_a", "database": "ems_demo.db", "table": "devices",
                    "confirm": "devices", "version": sc2["schema_version"],
                })
                self.assertFalse(err, drp)

                # DELETE /mcp 关闭会话
                del_req = urllib.request.Request(f"{base}/mcp", headers={"Mcp-Session-Id": sid}, method="DELETE")
                with urllib.request.urlopen(del_req, timeout=10) as resp:
                    self.assertEqual(resp.status, 204)
            finally:
                server.shutdown()
                server.server_close()

    def test_readonly_mode_blocks_writes_but_allows_select_sql(self) -> None:
        with tempfile.TemporaryDirectory(prefix="rtdb-mcp-ro-") as tmp:
            # 先用可写实例初始化一个库与表
            w_mcp, w_close = create_standalone_mcp_server(workspace_dir=Path(tmp), readonly=False)
            try:
                r1 = w_mcp.toolset.call_tool("rtdb_create_database", {"name": "prod"})
                self.assertFalse(r1["isError"])
                r2 = w_mcp.toolset.call_tool("rtdb_create_table", {
                    "database": "prod.db",
                    "definition": {
                        "head": {"eng_name": "cfg", "chn_name": "配置"},
                        "columns": [{"eng_name": "k", "chn_name": "键", "primary_key": True, "data_type": "str", "disp_type": "文本", "disp_menu": ""}],
                    },
                })
                self.assertFalse(r2["isError"])
                r3 = w_mcp.toolset.call_tool("rtdb_insert_rows", {"database": "prod.db", "table": "cfg", "rows": [{"k": "ok"}]})
                self.assertFalse(r3["isError"])
            finally:
                w_close()

            # 切换为只读模式：禁止写操作，但放行纯 SELECT
            ro_mcp, ro_close = create_standalone_mcp_server(workspace_dir=Path(tmp), readonly=True)
            try:
                blocked = ro_mcp.toolset.call_tool_safe_sql_check("rtdb_insert_rows", {"database": "prod.db", "table": "cfg", "rows": [{"k": "bad"}]})
                self.assertTrue(blocked["isError"])
                self.assertIn("只读模式", blocked["content"][0]["text"])

                blocked_dml = ro_mcp.toolset.call_tool_safe_sql_check("rtdb_execute_sql", {
                    "database": "prod.db", "table": "cfg", "sql": 'DELETE FROM "cfg"', "confirm": "cfg",
                })
                self.assertTrue(blocked_dml["isError"])

                allowed_sel = ro_mcp.toolset.call_tool_safe_sql_check("rtdb_execute_sql", {
                    "database": "prod.db", "table": "cfg", "sql": 'SELECT * FROM "cfg"',
                })
                self.assertFalse(allowed_sel["isError"])
                self.assertEqual(json.loads(allowed_sel["content"][0]["text"])["rows"][0]["k"], "ok")
            finally:
                ro_close()

    def test_stdio_ndjson_and_content_length_framing(self) -> None:
        with tempfile.TemporaryDirectory(prefix="rtdb-mcp-stdio-") as tmp:
            mcp, close_all = create_standalone_mcp_server(workspace_dir=Path(tmp), readonly=True)
            try:
                msg1 = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}).encode("utf-8")
                msg2 = json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}).encode("utf-8")
                raw_in = msg1 + b"\n" + f"Content-Length: {len(msg2)}\r\n\r\n".encode("ascii") + msg2
                stdin = io.BytesIO(raw_in)
                stdout = io.BytesIO()
                serve_stdio(mcp, stdin=stdin, stdout=stdout)
                out_bytes = stdout.getvalue()
                # 第一条 NDJSON 响应 + 第二条 Content-Length 帧响应
                first_line, rest = out_bytes.split(b"\n", 1)
                self.assertEqual(json.loads(first_line.decode("utf-8"))["id"], 1)
                self.assertTrue(rest.startswith(b"Content-Length:"))
                _, body = rest.split(b"\r\n\r\n", 1)
                parsed2 = json.loads(body.decode("utf-8"))
                self.assertEqual(parsed2["id"], 2)
                self.assertEqual(len(parsed2["result"]["tools"]), 29)
            finally:
                close_all()

    def test_fast_listing_cache_and_large_native_table_fast_count(self) -> None:
        import sqlite3
        from unittest import mock
        from core.sqlite_schema import write_embedded_definition
        from core.table_schema import TableDefinition
        from web import sqlite_service, management

        with tempfile.TemporaryDirectory(prefix="rtdb-mcp-fast-") as tmp:
            root = Path(tmp)
            # 1. 创建一个原生 SQLite 数据库用于测试单连接列举与大表 O(1) 快速估算
            native_db = root / "big_native.db"
            tdef = TableDefinition.from_mapping(
                {
                    "head": {"chn_name": "负荷表", "eng_name": "loads"},
                    "columns": [
                        {"chn_name": "编号", "eng_name": "id", "primary_key": True, "data_type": "int", "disp_type": "整数", "disp_menu": ""},
                        {"chn_name": "负荷", "eng_name": "mw", "primary_key": False, "data_type": "double", "disp_type": "浮点数", "disp_menu": ""},
                    ],
                },
                native_db,
            )
            conn = sqlite3.connect(native_db)
            try:
                conn.execute('CREATE TABLE "loads" (id INTEGER PRIMARY KEY, mw REAL)')
                conn.executemany('INSERT INTO "loads" VALUES (?, ?)', [(i, float(i) * 1.5) for i in range(1, 26)])
                write_embedded_definition(conn, tdef, "big_native", "原生大库示范")
                conn.execute("ALTER TABLE rtdb_schema_database ADD COLUMN storage_format TEXT NOT NULL DEFAULT 'rtdb'")
                conn.execute("UPDATE rtdb_schema_database SET storage_format='native'")
                conn.commit()
            finally:
                conn.close()

            mcp, close_all = create_standalone_mcp_server(workspace_dir=root, readonly=False)
            try:
                # 2. 验证工作区目录列表缓存命中 + 创建新目录/库后主动失效立即可见
                ws1 = json.loads(mcp.toolset.call_tool("rtdb_list_workspaces", {})["content"][0]["text"])
                paths1 = {d["path"] for d in ws1["directories"]}
                self.assertIn(".", paths1)

                r_dir = mcp.toolset.call_tool("rtdb_create_directory", {"workspace": ".", "name": "sub_station"})
                self.assertFalse(r_dir["isError"], r_dir)
                ws2 = json.loads(mcp.toolset.call_tool("rtdb_list_workspaces", {})["content"][0]["text"])
                paths2 = {d["path"] for d in ws2["directories"]}
                self.assertIn("sub_station", paths2)

                # 3. 验证 include_row_counts=False 跳过行数统计
                res_no_cnt = json.loads(mcp.toolset.call_tool("rtdb_list_tables", {
                    "database": "big_native.db", "include_row_counts": False,
                })["content"][0]["text"])
                self.assertEqual(res_no_cnt["total"], 1)
                self.assertIsNone(res_no_cnt["tables"][0]["row_count"])

                # 4. 模拟超大原生库（将快速计数阈值设为 1 字节）：验证 list_tables / get_schema / query_rows / execute_sql 均走快速估算路径
                with mock.patch.object(sqlite_service, "FAST_COUNT_FILE_BYTES", 1), \
                     mock.patch.object(management, "FAST_COUNT_FILE_BYTES", 1):
                    res_tbls = json.loads(mcp.toolset.call_tool("rtdb_list_tables", {
                        "database": "big_native.db",
                    })["content"][0]["text"])
                    self.assertEqual(res_tbls["tables"][0]["row_count"], 25)
                    self.assertTrue(res_tbls["tables"][0].get("row_count_approximate"))

                    res_schema = json.loads(mcp.toolset.call_tool("rtdb_get_schema", {
                        "database": "big_native.db", "table": "loads",
                    })["content"][0]["text"])
                    self.assertEqual(res_schema["row_count"], 25)
                    self.assertTrue(res_schema.get("row_count_approximate"))

                    res_rows = json.loads(mcp.toolset.call_tool("rtdb_query_rows", {
                        "database": "big_native.db", "table": "loads", "where": "mw > 10", "limit": 5,
                    })["content"][0]["text"])
                    self.assertEqual(len(res_rows["records"]), 5)
                    self.assertEqual(res_rows["table_total"], 25)

                    res_sql = json.loads(mcp.toolset.call_tool("rtdb_execute_sql", {
                        "database": "big_native.db", "table": "loads",
                        "sql": 'SELECT id, mw FROM "loads" WHERE id >= 10 ORDER BY id ASC',
                        "limit": 5,
                    })["content"][0]["text"])
                    self.assertEqual(len(res_sql["rows"]), 5)
                    self.assertEqual(res_sql["rows"][0]["id"], 10)
            finally:
                close_all()

    def test_runtime_log_mcp_tools(self) -> None:
        from datetime import datetime
        import os
        import time

        with tempfile.TemporaryDirectory(prefix="rtdb-mcp-rlog-") as tmp:
            root = Path(tmp)
            mcp, close_all = create_standalone_mcp_server(workspace_dir=root, readonly=False)
            try:
                rlog = mcp.toolset.workspaces.default.sqlite_manager.runtime_log
                rlog.log("INFO", "system", "startup", "RTDB MCP 运行日志测试启动")
                rlog.log("WARNING", "write", "retry", "高频表写入重试警告")
                rlog.log("ERROR", "sampler", "timeout", "采集周期超时异常")

                old_file = rlog.log_dir / "rtdb-runtime-20250101.log"
                old_file.write_text("2025-01-01 00:00:01.000 [ERROR] [system] [old] 过期日志记录\n", encoding="utf-8")
                old_ts = time.time() - 120 * 86400
                os.utime(old_file, (old_ts, old_ts))

                today_str = datetime.now().strftime("%Y-%m-%d")

                # 1. 列出运行日志文件（全量 + date + filename 过滤）
                r_list = mcp.toolset.call_tool("rtdb_list_runtime_log_files", {})
                self.assertFalse(r_list["isError"], r_list)
                d_list = json.loads(r_list["content"][0]["text"])
                self.assertGreaterEqual(d_list["total_files"], 2)
                self.assertGreater(d_list["total_bytes"], 0)
                self.assertIn(today_str, d_list["dates"])

                r_filtered = mcp.toolset.call_tool("rtdb_list_runtime_log_files", {"date": today_str, "filename": "rtdb-runtime"})
                self.assertFalse(r_filtered["isError"], r_filtered)
                d_filtered = json.loads(r_filtered["content"][0]["text"])
                self.assertEqual(d_filtered["matched_files"], 1)
                today_fname = d_filtered["files"][0]["name"]

                # 2. 按日期、文件名、关键字、级别查询日志内容
                r_err = mcp.toolset.call_tool("rtdb_query_runtime_logs", {
                    "date": today_str,
                    "filename": today_fname,
                    "level": "ERROR",
                    "keyword": "超时",
                    "limit": 20,
                })
                self.assertFalse(r_err["isError"], r_err)
                d_err = json.loads(r_err["content"][0]["text"])
                self.assertEqual(d_err["matched_lines"], 1)
                self.assertEqual(d_err["items"][0]["level"], "ERROR")
                self.assertIn("采集周期超时异常", d_err["items"][0]["message"])

                # 路径穿越必须拒绝
                r_bad = mcp.toolset.call_tool("rtdb_query_runtime_logs", {"filename": "../escape.log"})
                self.assertTrue(r_bad["isError"])

                # 3. 读取运行日志保留策略
                r_pol = mcp.toolset.call_tool("rtdb_get_runtime_log_policy", {})
                self.assertFalse(r_pol["isError"], r_pol)
                d_pol = json.loads(r_pol["content"][0]["text"])
                self.assertEqual(d_pol["retention_days"], 90)
                self.assertEqual(d_pol["default_retention_days"], 90)
                self.assertGreaterEqual(d_pol["file_count"], 2)
                self.assertGreater(d_pol["total_bytes"], 0)

                # 4. 设置保留天数并立即清理过期日志
                r_invalid = mcp.toolset.call_tool("rtdb_set_runtime_log_retention", {"retention_days": 0})
                self.assertTrue(r_invalid["isError"])

                r_set = mcp.toolset.call_tool("rtdb_set_runtime_log_retention", {"retention_days": 30})
                self.assertFalse(r_set["isError"], r_set)
                d_set = json.loads(r_set["content"][0]["text"])
                self.assertEqual(d_set["retention_days"], 30)
                self.assertEqual(d_set["cleanup"]["removed_files"], 1)
                self.assertFalse(old_file.exists())

                r_pol2 = mcp.toolset.call_tool("rtdb_get_runtime_log_policy", {})
                d_pol2 = json.loads(r_pol2["content"][0]["text"])
                self.assertEqual(d_pol2["retention_days"], 30)
            finally:
                close_all()

            # 只读模式应禁止修改日志保留策略
            ro_mcp, ro_close = create_standalone_mcp_server(workspace_dir=root, readonly=True)
            try:
                blocked = ro_mcp.toolset.call_tool("rtdb_set_runtime_log_retention", {"retention_days": 60})
                self.assertTrue(blocked["isError"])
                self.assertIn("只读模式", blocked["content"][0]["text"])
            finally:
                ro_close()

    def test_edit_cells_passthrough_base_values_and_force_under_high_freq_refresh(self) -> None:
        """验证通过 MCP 编辑高频刷新表时，透传 base_values 与 force 不会陷入 409 死循环。"""
        with tempfile.TemporaryDirectory(prefix="rtdb-mcp-hfreq-") as tmp:
            mcp, close_all = create_standalone_mcp_server(workspace_dir=Path(tmp), readonly=False)
            try:
                r1 = mcp.toolset.call_tool("rtdb_create_database", {"name": "scada_live"})
                self.assertFalse(r1["isError"], r1)
                r2 = mcp.toolset.call_tool("rtdb_create_table", {
                    "database": "scada_live.db",
                    "definition": {
                        "head": {"eng_name": "fes_yc_live", "chn_name": "遥测实时表"},
                        "columns": [
                            {"eng_name": "id", "chn_name": "编号", "primary_key": True, "data_type": "int", "disp_type": "整数", "disp_menu": ""},
                            {"eng_name": "name", "chn_name": "测点名称", "primary_key": False, "data_type": "str", "disp_type": "文本", "disp_menu": ""},
                            {"eng_name": "value", "chn_name": "实时值", "primary_key": False, "data_type": "double", "disp_type": "浮点数", "disp_menu": ""},
                            {"eng_name": "refresh_time", "chn_name": "刷新时间", "primary_key": False, "data_type": "int", "disp_type": "整数", "disp_menu": ""},
                        ],
                    },
                })
                self.assertFalse(r2["isError"], r2)
                r3 = mcp.toolset.call_tool("rtdb_insert_rows", {
                    "database": "scada_live.db",
                    "table": "fes_yc_live",
                    "rows": [{"id": 1, "name": "1号母线电压", "value": 220.5, "refresh_time": 1000}],
                })
                self.assertFalse(r3["isError"], r3)

                q1 = json.loads(mcp.toolset.call_tool("rtdb_query_rows", {
                    "database": "scada_live.db", "table": "fes_yc_live",
                })["content"][0]["text"])
                stale_ref = q1["records"][0]["ref"]

                # 模拟后台高频采集线程刷新动态列 value 与 refresh_time（行整行 version 变化）
                r_bg = mcp.toolset.call_tool("rtdb_edit_cells", {
                    "database": "scada_live.db",
                    "table": "fes_yc_live",
                    "edits": [{
                        "key": stale_ref["key"],
                        "version": stale_ref["version"],
                        "values": {"value": 221.8, "refresh_time": 2000},
                    }],
                })
                self.assertFalse(r_bg["isError"], r_bg)

                # 1) 携带 base_values 编辑未变化的静态列 name：尽管整行 version 已变，也不应报 409
                r_base_ok = mcp.toolset.call_tool("rtdb_edit_cells", {
                    "database": "scada_live.db",
                    "table": "fes_yc_live",
                    "edits": [{
                        "key": stale_ref["key"],
                        "version": stale_ref["version"],
                        "values": {"name": "1号母线电压-改名"},
                        "base_values": {"name": "1号母线电压"},
                    }],
                })
                self.assertFalse(r_base_ok["isError"], r_base_ok)

                # 2) 外部已修改 name 后，再次用旧 base_values 提交必须报 409 冲突
                r_conflict = mcp.toolset.call_tool("rtdb_edit_cells", {
                    "database": "scada_live.db",
                    "table": "fes_yc_live",
                    "edits": [{
                        "key": stale_ref["key"],
                        "version": stale_ref["version"],
                        "values": {"name": "并发覆盖尝试"},
                        "base_values": {"name": "1号母线电压"},
                    }],
                })
                self.assertTrue(r_conflict["isError"])
                self.assertEqual(json.loads(r_conflict["content"][0]["text"]).get("status"), 409)

                # 3) 单项 force=True 强制保存成功
                r_item_force = mcp.toolset.call_tool("rtdb_edit_cells", {
                    "database": "scada_live.db",
                    "table": "fes_yc_live",
                    "edits": [{
                        "key": stale_ref["key"],
                        "version": stale_ref["version"],
                        "values": {"name": "单项强制保存"},
                        "force": True,
                    }],
                })
                self.assertFalse(r_item_force["isError"], r_item_force)

                # 4) 顶层 force=True 强制保存成功
                r_top_force = mcp.toolset.call_tool("rtdb_edit_cells", {
                    "database": "scada_live.db",
                    "table": "fes_yc_live",
                    "force": True,
                    "edits": [{
                        "key": stale_ref["key"],
                        "version": stale_ref["version"],
                        "values": {"name": "顶层强制保存"},
                    }],
                })
                self.assertFalse(r_top_force["isError"], r_top_force)

                q_final = json.loads(mcp.toolset.call_tool("rtdb_query_rows", {
                    "database": "scada_live.db", "table": "fes_yc_live",
                })["content"][0]["text"])
                self.assertEqual(q_final["records"][0]["row"]["name"], "顶层强制保存")
                self.assertEqual(q_final["records"][0]["row"]["value"], 221.8)
            finally:
                close_all()

    def test_mcp_2026_07_28_discover_and_stateless_calls(self) -> None:
        """验证 RTDB MCP 2026-07-28 无状态单次 POST、server/discover 与协议头/_meta 校验。"""
        import urllib.error

        with tempfile.TemporaryDirectory(prefix="rtdb-mcp-2026-") as tmp:
            server = create_sqlite_server("127.0.0.1", 0, workspace_dir=Path(tmp))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            host, port = server.server_address
            base = f"http://{host}:{port}"
            try:
                def raw_post(path: str, payload: dict, headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], dict]:
                    hdrs = {"Content-Type": "application/json", "Accept": "application/json"}
                    if headers:
                        hdrs.update(headers)
                    req = urllib.request.Request(
                        base + path,
                        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                        headers=hdrs,
                        method="POST",
                    )
                    try:
                        with urllib.request.urlopen(req, timeout=10) as resp:
                            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, json.loads(resp.read().decode("utf-8"))
                    except urllib.error.HTTPError as err:
                        try:
                            return err.code, {k.lower(): v for k, v in err.headers.items()}, json.loads(err.read().decode("utf-8"))
                        finally:
                            err.close()

                # 1. GET /mcp 宣告最新协议版本 2026-07-28
                with urllib.request.urlopen(f"{base}/mcp", timeout=10) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(resp.headers.get("MCP-Protocol-Version"), "2026-07-28")
                    info = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(info["supported_versions"][0], "2026-07-28")

                # 2. 无需 initialize / Mcp-Session-Id，单次 POST 调用 server/discover
                meta_2026 = {
                    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
                    "io.modelcontextprotocol/clientCapabilities": {},
                    "io.modelcontextprotocol/clientInfo": {"name": "rtdb-modern-test", "version": "1.0"},
                }
                st, hdrs, disc = raw_post(
                    "/mcp",
                    {"jsonrpc": "2.0", "id": 101, "method": "server/discover", "params": {"_meta": meta_2026}},
                    {"MCP-Protocol-Version": "2026-07-28"},
                )
                self.assertEqual(st, 200)
                self.assertEqual(hdrs.get("mcp-protocol-version"), "2026-07-28")
                self.assertNotIn("mcp-session-id", hdrs)
                self.assertEqual(disc["result"]["supportedVersions"][0], "2026-07-28")
                self.assertEqual(disc["result"]["resultType"], "complete")
                self.assertEqual(disc["result"]["_meta"]["io.modelcontextprotocol/serverInfo"]["name"], "rtdb-mcp-server")

                # 3. 无需会话直接调用 tools/list 与 tools/call
                st, hdrs, tl = raw_post(
                    "/api/mcp",
                    {"jsonrpc": "2.0", "id": 102, "method": "tools/list", "params": {"_meta": meta_2026}},
                    {"MCP-Protocol-Version": "2026-07-28"},
                )
                self.assertEqual(st, 200)
                self.assertEqual(hdrs.get("mcp-protocol-version"), "2026-07-28")
                self.assertEqual(len(tl["result"]["tools"]), 29)
                self.assertEqual(tl["result"]["resultType"], "complete")

                st, hdrs, tc = raw_post(
                    "/mcp",
                    {
                        "jsonrpc": "2.0",
                        "id": 103,
                        "method": "tools/call",
                        "params": {"name": "rtdb_list_workspaces", "arguments": {}, "_meta": meta_2026},
                    },
                    {"MCP-Protocol-Version": "2026-07-28"},
                )
                self.assertEqual(st, 200)
                self.assertFalse(tc["result"]["isError"])
                self.assertEqual(tc["result"]["resultType"], "complete")

                # 4. Header 与 _meta 不一致 -> HTTP 400 + -32020
                st_mm, _, mm = raw_post(
                    "/mcp",
                    {"jsonrpc": "2.0", "id": 104, "method": "ping", "params": {"_meta": meta_2026}},
                    {"MCP-Protocol-Version": "2025-03-26"},
                )
                self.assertEqual(st_mm, 400)
                self.assertEqual(mm["error"]["code"], -32020)

                # 5. 不支持的协议版本 -> HTTP 400 + -32022
                st_us, _, us = raw_post(
                    "/mcp",
                    {"jsonrpc": "2.0", "id": 105, "method": "ping", "params": {}},
                    {"MCP-Protocol-Version": "2099-01-01"},
                )
                self.assertEqual(st_us, 400)
                self.assertEqual(us["error"]["code"], -32022)
                self.assertIn("2026-07-28", us["error"]["data"]["supported"])
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
