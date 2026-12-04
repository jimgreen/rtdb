"""RTDB DeepSeek + Agent Harness AI 助手端到端单元测试。"""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from web.ai_assistant import AIAssistantService, is_readonly_sql_statement, mask_api_key
from web.sqlite_server import create_sqlite_server


def _http_json(
    url: str,
    method: str = "GET",
    payload: dict | None = None,
    *,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict]:
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req_headers = dict(headers or {})
    if data is not None:
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, method=method, headers=req_headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def _read_sse_events(
    url: str,
    payload: dict,
    *,
    on_event=None,
    headers: dict[str, str] | None = None,
) -> list[tuple[str, dict]]:
    """消费 SSE 响应流，支持在收到 approval_required / tool_start 时实时回调接口。"""
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req_headers = {"Content-Type": "application/json", "Accept": "text/event-stream", **(headers or {})}
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers=req_headers,
    )
    events: list[tuple[str, dict]] = []
    with urllib.request.urlopen(req, timeout=20) as resp:
        ev_name = "message"
        data_lines: list[str] = []
        while True:
            raw = resp.readline()
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
            if line == "":
                if data_lines:
                    parsed = json.loads("\n".join(data_lines))
                    events.append((ev_name, parsed))
                    if on_event is not None:
                        on_event(ev_name, parsed)
                ev_name = "message"
                data_lines = []
                continue
            if line.startswith(":"):
                continue
            if line.startswith("event:"):
                ev_name = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
    return events


def _make_chunks(*, content: str = "", reasoning: str = "", tool_calls: list[dict] | None = None):
    chunks = []
    if reasoning:
        chunks.append({"choices": [{"delta": {"reasoning_content": reasoning}}]})
    if content:
        chunks.append({"choices": [{"delta": {"content": content}}]})
    if tool_calls:
        delta_tcs = []
        for idx, tc in enumerate(tool_calls):
            delta_tcs.append({
                "index": idx,
                "id": tc.get("id") or f"call_{idx}",
                "type": "function",
                "function": {
                    "name": tc["name"],
                    "arguments": json.dumps(tc.get("arguments") or {}, ensure_ascii=False),
                },
            })
        chunks.append({"choices": [{"delta": {"tool_calls": delta_tcs}}]})
    chunks.append({"choices": [{"delta": {}}], "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30}})
    return chunks


class AIAssistantHarnessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.ws_root = self.root / "workspace"
        self.ws_root.mkdir(parents=True, exist_ok=True)
        self.server = create_sqlite_server(
            host="127.0.0.1",
            port=0,
            root=self.root,
            workspace_dir=self.ws_root,
            mcp_readonly=False,
        )
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

        def _stop_server():
            self.server.shutdown()
            self.server.server_close()
            self.thread.join(timeout=5)

        self.addCleanup(_stop_server)

        # 准备测试数据库与数据表（直接通过 MCP 工具初始化，验证端到端闭环）
        toolset = self.server.ai_service.harness.toolset
        r1 = toolset.call_tool("rtdb_create_database", {"workspace": "", "name": "demo", "chn_name": "测试库"})
        self.assertFalse(r1["isError"], r1)
        r2 = toolset.call_tool("rtdb_create_table", {
            "workspace": "",
            "database": "demo.db",
            "definition": {
                "head": {"eng_name": "devices", "chn_name": "设备表"},
                "columns": [
                    {"eng_name": "id", "chn_name": "编号", "data_type": "int", "primary_key": True, "disp_type": "整数", "disp_menu": ""},
                    {"eng_name": "name", "chn_name": "名称", "data_type": "str", "primary_key": False, "disp_type": "文本", "disp_menu": ""},
                    {"eng_name": "voltage", "chn_name": "电压", "data_type": "double", "primary_key": False, "disp_type": "浮点数", "disp_menu": ""},
                ],
            },
        })
        self.assertFalse(r2["isError"], r2)
        r3 = toolset.call_tool("rtdb_insert_rows", {
            "workspace": "",
            "database": "demo.db",
            "table": "devices",
            "rows": [
                {"id": 1, "name": "1号主变", "voltage": 220.5},
                {"id": 2, "name": "2号主变", "voltage": 238.9},
            ],
        })
        self.assertFalse(r3["isError"], r3)

    def tearDown(self):
        pass

    def _install_mock_requester(self, script_fn):
        self.server.ai_service.client._custom_requester = script_fn

    def test_helpers_mask_and_sql_classifier(self):
        self.assertEqual(mask_api_key("sk-1234567890abcd"), "sk-1****abcd")
        self.assertEqual(mask_api_key(""), "")
        self.assertTrue(is_readonly_sql_statement("SELECT * FROM devices WHERE voltage > 230"))
        self.assertTrue(is_readonly_sql_statement("WITH t AS (SELECT id FROM devices) SELECT * FROM t;"))
        self.assertFalse(is_readonly_sql_statement("DELETE FROM devices WHERE id = 1"))
        self.assertFalse(is_readonly_sql_statement("SELECT 1; DROP TABLE devices"))

    def test_config_masking_persistence_and_connection_test(self):
        status, cfg = _http_json(f"{self.base_url}/api/ai/config")
        self.assertEqual(status, 200)
        self.assertEqual(cfg["model"], "deepseek-chat")
        self.assertEqual(cfg["tools_count"], 25)
        self.assertNotIn("api_key", cfg)

        status, updated = _http_json(f"{self.base_url}/api/ai/config", "PUT", {
            "api_key": "sk-test-secret-9988",
            "model": "deepseek-reasoner",
            "permission_mode": "supervised",
            "max_steps": 6,
            "temperature": 0.3,
        })
        self.assertEqual(status, 200)
        self.assertTrue(updated["has_api_key"])
        self.assertEqual(updated["api_key_masked"], "sk-t****9988")
        self.assertEqual(updated["model"], "deepseek-reasoner")
        self.assertEqual(updated["max_steps"], 6)
        self.assertNotIn("sk-test-secret-9988", json.dumps(updated))

        self._install_mock_requester(lambda **kw: _make_chunks(content="OK"))
        status, test_res = _http_json(f"{self.base_url}/api/ai/test", "POST", {})
        self.assertEqual(status, 200)
        self.assertTrue(test_res["ok"])
        self.assertEqual(test_res["reply"], "OK")

    def test_multi_step_tool_harness_and_context_autofill(self):
        """验证 DeepSeek R1 推理 + 上下文自动补全 database/table + 工具结果喂回闭环。"""
        _http_json(f"{self.base_url}/api/ai/config", "PUT", {"api_key": "sk-mock-0001"})
        call_round = {"n": 0}
        captured_messages = []

        def fake_stream(**kwargs):
            call_round["n"] += 1
            captured_messages.append(kwargs["messages"])
            if call_round["n"] == 1:
                # 故意省略 database 和 table，检验 Harness 根据 UI 上下文自动补参
                return _make_chunks(
                    reasoning="先查询当前表数据确认电压越限情况。",
                    tool_calls=[{"id": "c1", "name": "rtdb_query_rows", "arguments": {"limit": 10}}],
                )
            return _make_chunks(content="已查到 2 条记录，其中 `2号主变` 电压为 **238.9**。")

        self._install_mock_requester(fake_stream)
        events = _read_sse_events(f"{self.base_url}/api/ai/chat", {
            "message": "查一下当前表里电压偏高的设备",
            "model": "deepseek-reasoner",
            "permission_mode": "readonly",
            "context": {"workspace": "", "database": "demo.db", "table": "devices", "lang": "zh-CN"},
        })
        names = [e[0] for e in events]
        self.assertIn("meta", names)
        self.assertIn("reasoning", names)
        self.assertIn("tool_start", names)
        self.assertIn("tool_result", names)
        self.assertIn("delta", names)
        self.assertIn("done", names)

        # 验证首轮 system prompt 已自动注入当前表字段速览
        sys_prompt = captured_messages[0][0]["content"]
        self.assertIn("voltage (电压)", sys_prompt)
        # 验证工具返回真实数据
        tool_res = [d for ev, d in events if ev == "tool_result"][0]
        self.assertFalse(tool_res["is_error"])
        self.assertIn("238.9", tool_res["preview"])

    def test_readonly_blocks_writes_but_allows_select_sql(self):
        _http_json(f"{self.base_url}/api/ai/config", "PUT", {"api_key": "sk-mock-0002"})
        step = {"n": 0}

        def fake_stream(**kwargs):
            step["n"] += 1
            if step["n"] == 1:
                return _make_chunks(tool_calls=[
                    {"id": "q1", "name": "rtdb_execute_sql", "arguments": {"sql": "SELECT COUNT(*) AS cnt FROM devices"}},
                    {"id": "w1", "name": "rtdb_delete_rows", "arguments": {"keys": [1]}},
                ])
            return _make_chunks(content="查询成功，删除被只读策略拦截。")

        self._install_mock_requester(fake_stream)
        events = _read_sse_events(f"{self.base_url}/api/ai/chat", {
            "message": "统计数量并删掉 1 号",
            "permission_mode": "readonly",
            "context": {"workspace": "", "database": "demo.db", "table": "devices"},
        })
        results = {d["call_id"]: d for ev, d in events if ev == "tool_result"}
        self.assertFalse(results["q1"]["is_error"])
        self.assertTrue(results["w1"]["is_error"])
        self.assertIn("只读巡检", results["w1"]["preview"])

    def test_hitl_approval_approve_and_reject_high_risk(self):
        """验证 supervised 批准写入触发 ui_refresh，以及 auto_write 仍强制高危审批且拒绝不伤数据。"""
        _http_json(f"{self.base_url}/api/ai/config", "PUT", {"api_key": "sk-mock-0003"})

        # 场景 1：supervised 模式发起 rtdb_insert_rows，前端批准后成功写入并触发 ui_refresh
        step1 = {"n": 0}

        def stream_insert(**kwargs):
            step1["n"] += 1
            if step1["n"] == 1:
                return _make_chunks(tool_calls=[{
                    "id": "ins1",
                    "name": "rtdb_insert_rows",
                    "arguments": {"rows": [{"id": 3, "name": "3号主变", "voltage": 221.0}]},
                }])
            return _make_chunks(content="已新增 3 号主变。")

        self._install_mock_requester(stream_insert)

        def auto_approve(ev, data):
            if ev == "approval_required":
                threading.Thread(
                    target=_http_json,
                    args=(f"{self.base_url}/api/ai/approvals/{data['approval_id']}", "POST", {"decision": "approve"}),
                    daemon=True,
                ).start()

        events1 = _read_sse_events(
            f"{self.base_url}/api/ai/chat",
            {
                "message": "新增 3 号主变",
                "permission_mode": "supervised",
                "context": {"workspace": "", "database": "demo.db", "table": "devices"},
            },
            on_event=auto_approve,
        )
        ev_names1 = [e[0] for e in events1]
        self.assertIn("approval_required", ev_names1)
        self.assertIn("approval_resolved", ev_names1)
        self.assertIn("ui_refresh", ev_names1)
        # 核实数据库确实已有 3 条记录
        rows_after = self.server.ai_service.harness.toolset.call_tool(
            "rtdb_query_rows", {"workspace": "", "database": "demo.db", "table": "devices"}
        )
        self.assertEqual(rows_after["structuredContent"]["total"], 3)

        # 场景 2：auto_write 模式发起高危 rtdb_clear_table，仍必须人工审批；拒绝后 3 条记录完好
        step2 = {"n": 0}

        def stream_clear(**kwargs):
            step2["n"] += 1
            if step2["n"] == 1:
                return _make_chunks(tool_calls=[{
                    "id": "clr1",
                    "name": "rtdb_clear_table",
                    "arguments": {"confirm": "devices", "expected_count": 3},
                }])
            return _make_chunks(content="已取消清空操作。")

        self._install_mock_requester(stream_clear)

        def auto_reject(ev, data):
            if ev == "approval_required":
                self.assertEqual(data["risk_level"], "high_risk")
                threading.Thread(
                    target=_http_json,
                    args=(f"{self.base_url}/api/ai/approvals/{data['approval_id']}", "POST", {
                        "decision": "reject",
                        "reason": "生产表禁止清空",
                    }),
                    daemon=True,
                ).start()

        events2 = _read_sse_events(
            f"{self.base_url}/api/ai/chat",
            {
                "message": "清空 devices 表",
                "permission_mode": "auto_write",
                "context": {"workspace": "", "database": "demo.db", "table": "devices"},
            },
            on_event=auto_reject,
        )
        tool_res2 = [d for ev, d in events2 if ev == "tool_result"][0]
        self.assertTrue(tool_res2["is_error"])
        self.assertIn("生产表禁止清空", tool_res2["preview"])
        rows_final = self.server.ai_service.harness.toolset.call_tool(
            "rtdb_query_rows", {"workspace": "", "database": "demo.db", "table": "devices"}
        )
        self.assertEqual(rows_final["structuredContent"]["total"], 3)

    def test_static_ai_assets_served(self):
        for path in ("/", "/static/ai_assistant.js", "/static/app.js", "/static/i18n.js", "/static/app.css"):
            with urllib.request.urlopen(f"{self.base_url}{path}", timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                body = resp.read().decode("utf-8")
                if path == "/":
                    self.assertIn("open-ai-assistant", body)
                    self.assertIn("/static/ai_assistant.js", body)

    def test_live_steer_injects_into_running_harness(self):
        """验证任务执行中调用 POST /api/ai/runs/{run_id}/steer 可实时注入补充指令并被下一轮落实。"""
        _http_json(f"{self.base_url}/api/ai/config", "PUT", {"api_key": "sk-mock-steer"})
        steer_ready = threading.Event()
        round_state = {"n": 0, "saw_steer": False}

        def fake_stream(**kwargs):
            round_state["n"] += 1
            msgs = kwargs["messages"]
            if round_state["n"] == 1:
                return _make_chunks(tool_calls=[{"id": "s1", "name": "rtdb_query_rows", "arguments": {"limit": 5}}])
            # 等待主测试线程通过 HTTP 注入 steer（最多 2 秒），或在第二轮检查是否已包含插入指令
            if any("按电压降序" in str(m.get("content", "")) for m in msgs):
                round_state["saw_steer"] = True
                return _make_chunks(content="已按插入要求按电压降序排列并输出结论。")
            steer_ready.wait(timeout=2.0)
            return _make_chunks(content="初步结论完成。")

        self._install_mock_requester(fake_stream)
        captured_run_id = {"id": ""}
        steer_sent = {"done": False}
        cid_headers = {"X-AI-Client-Id": "ai-steer-user"}

        def on_ev(ev, data):
            if ev == "meta":
                captured_run_id["id"] = data["run_id"]
            if ev == "tool_start" and captured_run_id["id"] and not steer_sent["done"]:
                steer_sent["done"] = True
                # 同步发出 steer（此时正在工具执行阶段，必被本轮之后立刻消费）
                st_code, st_res = _http_json(
                    f"{self.base_url}/api/ai/runs/{captured_run_id['id']}/steer",
                    "POST",
                    {"text": "补充：结果请按电压降序展示"},
                    headers=cid_headers,
                )
                self.assertEqual(st_code, 200)
                self.assertTrue(st_res["injected"])
                # 校验其他客户端越权插入会被 403 拦截
                bad_code, _ = _http_json(
                    f"{self.base_url}/api/ai/runs/{captured_run_id['id']}/steer",
                    "POST",
                    {"text": "越权注入"},
                    headers={"X-AI-Client-Id": "ai-other-user"},
                )
                self.assertEqual(bad_code, 403)
                steer_ready.set()

        events = _read_sse_events(
            f"{self.base_url}/api/ai/chat",
            {
                "message": "查询设备表",
                "permission_mode": "readonly",
                "context": {"workspace": "", "database": "demo.db", "table": "devices"},
            },
            on_event=on_ev,
            headers=cid_headers,
        )
        ev_names = [e[0] for e in events]
        self.assertIn("steer_injected", ev_names)
        self.assertTrue(round_state["saw_steer"])
        done_ev = [d for ev, d in events if ev == "done"][-1]
        self.assertEqual(done_ev["steers"], ["补充：结果请按电压降序展示"])

    def test_55_concurrent_users_isolated_without_conflict(self):
        """压力验证：55 名独立用户并发使用 AI 助手（含真实工具查库），互不阻塞、零串台、会话严格隔离。"""
        _http_json(f"{self.base_url}/api/ai/config", "PUT", {"api_key": "sk-mock-55"})
        user_count = 55
        barrier = threading.Barrier(user_count)
        errors: list[str] = []
        results: dict[int, str] = {}
        res_lock = threading.Lock()

        def concurrent_stream(**kwargs):
            msgs = kwargs["messages"]
            # 从最后一条或首条用户消息提取用户编号
            uid_txt = ""
            for m in msgs:
                if m.get("role") == "user":
                    uid_txt = str(m.get("content", ""))
                    break
            has_tool_reply = any(m.get("role") == "tool" for m in msgs)
            if not has_tool_reply:
                return _make_chunks(tool_calls=[{
                    "id": f"tc_{threading.get_ident()}",
                    "name": "rtdb_query_rows",
                    "arguments": {"limit": 2},
                }])
            return _make_chunks(content=f"DONE_FOR::{uid_txt}")

        self._install_mock_requester(concurrent_stream)

        def worker(idx: int):
            cid = f"user-{idx:02d}"
            prompt = f"REQ_USER_{idx:02d}"
            try:
                barrier.wait(timeout=15)
                events = _read_sse_events(
                    f"{self.base_url}/api/ai/chat",
                    {
                        "message": prompt,
                        "model": "deepseek-chat" if idx % 2 == 0 else "deepseek-reasoner",
                        "permission_mode": "readonly",
                        "context": {"workspace": "", "database": "demo.db", "table": "devices"},
                    },
                    headers={"X-AI-Client-Id": cid},
                )
                answer = "".join(d.get("delta", "") for ev, d in events if ev == "delta")
                tool_ok = any(ev == "tool_result" and not d.get("is_error") for ev, d in events)
                if not tool_ok or answer != f"DONE_FOR::{prompt}":
                    with res_lock:
                        errors.append(f"{cid}: tool_ok={tool_ok}, answer={answer!r}")
                else:
                    with res_lock:
                        results[idx] = answer
            except Exception as exc:
                with res_lock:
                    errors.append(f"{cid}: {exc!r}")

        threads = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(user_count)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=30)

        self.assertEqual(errors, [], f"55人并发存在错误: {errors[:5]}")
        self.assertEqual(len(results), user_count)

        # 验证会话按 client_id 严格隔离（每个用户仅看到自己的会话，且不能删除他人会话）
        s0_code, s0_data = _http_json(f"{self.base_url}/api/ai/sessions", headers={"X-AI-Client-Id": "user-00"})
        self.assertEqual(s0_code, 200)
        self.assertEqual(len(s0_data["sessions"]), 1)
        sid0 = s0_data["sessions"][0]["session_id"]

        forbid_code, _ = _http_json(
            f"{self.base_url}/api/ai/sessions/{sid0}",
            "DELETE",
            headers={"X-AI-Client-Id": "user-01"},
        )
        self.assertEqual(forbid_code, 403)


if __name__ == "__main__":
    unittest.main()
