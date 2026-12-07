"""RTDB AI 助手后端：基于 DeepSeek 流式接口与 Agent Harness 执行控制框架。

特性：
1. 零外部依赖：完全使用 Python 3.11+ 标准库（urllib / ssl / threading / queue）。
2. DeepSeek 适配：支持 deepseek-chat（V3）与 deepseek-reasoner（R1，含 reasoning_content）
   以及任意 OpenAI Chat Completions 兼容端点。
3. Agent Harness 护栏：
   - Context Engineering：自动注入当前工作区、数据库、当前表结构与 SQL 栏状态；
   - Tool Harness：复用 RTDBMCPToolset 全部 25 个 rtdb_* 工具与沙箱/乐观锁/审计；
   - Safety Gate + HITL：三级权限（readonly / supervised / auto_write），高危写操作始终强制人工审批；
   - Loop Guard：步数预算、输出截断、连续错误熔断与实时取消中止；
   - UI Action Bridge：写操作成功后推送 ui_refresh 事件，驱动前端主界面实时刷新。
"""
from __future__ import annotations

import json
import os
import queue
import re
import ssl
import threading
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

from .errors import APIError
from .mcp_tools import RTDBMCPToolset
from .sqlite_service import atomic_json, browser_value

DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-chat"
SUPPORTED_MODELS = ("deepseek-chat", "deepseek-reasoner")
PERMISSION_MODES = ("readonly", "supervised", "auto_write")

DEFAULT_MAX_STEPS = 8
MAX_ALLOWED_STEPS = 20
DEFAULT_TIMEOUT_S = 90
TOOL_OUTPUT_MAX_CHARS = 12_000
APPROVAL_TIMEOUT_S = 180.0
MAX_SESSIONS = 512
MAX_SESSION_MESSAGES = 40
# 支持至少 50+ 人同时独立并发 AI 交互（默认 64 路全局并行，单客户端最多 2 路并行）
MAX_CONCURRENT_RUNS = 64
MAX_RUNS_PER_CLIENT = 2


def normalize_client_id(raw: Any) -> str:
    """规范化前端独立客户端标识（用于多人并发会话、运行态与审批隔离）。"""
    cleaned = re.sub(r"[^A-Za-z0-9_.-]", "", str(raw or "").strip())
    return cleaned[:48] or "default"

# 用于判断 rtdb_execute_sql 是否为纯只读查询语句
_READONLY_SQL_HEAD_RE = re.compile(r"^\s*(?:SELECT|WITH|EXPLAIN)\b", re.IGNORECASE)
_WRITE_SQL_KEYWORD_RE = re.compile(
    r"\b(?:INSERT|UPDATE|DELETE|REPLACE|DROP|ALTER|CREATE|ATTACH|DETACH|VACUUM|PRAGMA|REINDEX)\b",
    re.IGNORECASE,
)

# 各类写操作成功后的 UI 联动刷新范围
_REFRESH_SCOPE_BY_TOOL: dict[str, str] = {
    "rtdb_create_directory": "workspaces",
    "rtdb_create_database": "databases",
    "rtdb_create_table": "tables",
    "rtdb_update_schema": "schema",
    "rtdb_delete_empty_table": "tables",
    "rtdb_insert_rows": "rows",
    "rtdb_edit_cells": "rows",
    "rtdb_delete_rows": "rows",
    "rtdb_clear_table": "rows",
    "rtdb_import_data": "rows",
    "rtdb_execute_sql": "rows",
    "rtdb_configure_sample_trends": "sample_trends",
}


def mask_api_key(key: str) -> str:
    """将 API Key 掩码化，避免在接口响应或日志中泄露明文。"""
    text = (key or "").strip()
    if not text:
        return ""
    if len(text) <= 8:
        return "*" * len(text)
    return f"{text[:4]}****{text[-4:]}"


def _strip_sql_comments_and_strings(sql: str) -> str:
    """移除 SQL 注释与单引号字符串内容，辅助判断是否包含写关键字或多语句。"""
    cleaned = re.sub(r"--[^\n]*", " ", sql)
    cleaned = re.sub(r"/\*.*?\*/", " ", cleaned, flags=re.DOTALL)
    cleaned = re.sub(r"'(?:''|[^'])*'", "''", cleaned)
    return cleaned.strip()


def is_readonly_sql_statement(sql: str) -> bool:
    """判断传入 SQL 是否为单条纯只读 SELECT / WITH / EXPLAIN 语句。"""
    if not isinstance(sql, str) or not sql.strip():
        return False
    cleaned = _strip_sql_comments_and_strings(sql).rstrip(";").strip()
    if not cleaned or ";" in cleaned:
        return False
    if not _READONLY_SQL_HEAD_RE.match(cleaned):
        return False
    return _WRITE_SQL_KEYWORD_RE.search(cleaned) is None


def _normalize_completions_url(base_url: str) -> str:
    """将 DeepSeek / OpenAI 兼容 Base URL 规范化为 chat/completions 完整地址。"""
    url = (base_url or DEFAULT_BASE_URL).strip().rstrip("/")
    if not url:
        url = DEFAULT_BASE_URL
    if not url.startswith(("http://", "https://")):
        raise APIError(400, "DeepSeek API 地址必须以 http:// 或 https:// 开头")
    if url.endswith("/chat/completions"):
        return url
    if url.endswith("/v1"):
        return f"{url}/chat/completions"
    return f"{url}/v1/chat/completions"


def _truncate_text(text: str, limit: int = TOOL_OUTPUT_MAX_CHARS) -> tuple[str, bool]:
    """按字符上限截断超大工具输出，保留首尾结构信息。"""
    if len(text) <= limit:
        return text, False
    head = int(limit * 0.78)
    tail = max(200, limit - head - 80)
    omitted = len(text) - head - tail
    return (
        f"{text[:head]}\n\n... [Harness 已截断中间 {omitted} 字符，避免超出模型上下文窗口] ...\n\n{text[-tail:]}",
        True,
    )


class AIConfigStore:
    """AI 助手配置存储（合并环境变量与本地受保护 JSON 配置文件）。"""

    def __init__(self, config_path: Path) -> None:
        self.path = Path(config_path)
        self._lock = threading.Lock()
        self._data = self._load_from_disk()

    def _load_from_disk(self) -> dict[str, Any]:
        if not self.path.exists():
            return {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            return raw if isinstance(raw, dict) else {}
        except Exception:
            return {}

    def _effective_api_key(self) -> tuple[str, str]:
        file_key = str(self._data.get("api_key") or "").strip()
        env_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
        if file_key:
            return file_key, "config"
        if env_key:
            return env_key, "env"
        return "", "none"

    def effective(self) -> dict[str, Any]:
        """返回服务端内部使用的完整生效配置（含明文 api_key，不可直接暴露给前端）。"""
        with self._lock:
            api_key, key_source = self._effective_api_key()
            base_url = str(
                self._data.get("base_url")
                or os.environ.get("DEEPSEEK_BASE_URL", "")
                or DEFAULT_BASE_URL
            ).strip()
            model = str(
                self._data.get("model")
                or os.environ.get("DEEPSEEK_MODEL", "")
                or DEFAULT_MODEL
            ).strip()
            permission_mode = str(self._data.get("permission_mode") or "supervised").strip()
            if permission_mode not in PERMISSION_MODES:
                permission_mode = "supervised"
            max_steps = self._data.get("max_steps", DEFAULT_MAX_STEPS)
            try:
                max_steps = max(1, min(MAX_ALLOWED_STEPS, int(max_steps)))
            except (TypeError, ValueError):
                max_steps = DEFAULT_MAX_STEPS
            temperature = self._data.get("temperature", 0.2)
            try:
                temperature = max(0.0, min(1.5, float(temperature)))
            except (TypeError, ValueError):
                temperature = 0.2
            timeout_s = self._data.get("timeout_s", DEFAULT_TIMEOUT_S)
            try:
                timeout_s = max(10, min(300, int(timeout_s)))
            except (TypeError, ValueError):
                timeout_s = DEFAULT_TIMEOUT_S
            return {
                "api_key": api_key,
                "api_key_source": key_source,
                "base_url": base_url or DEFAULT_BASE_URL,
                "model": model or DEFAULT_MODEL,
                "permission_mode": permission_mode,
                "max_steps": max_steps,
                "temperature": temperature,
                "timeout_s": timeout_s,
            }

    def public_view(self) -> dict[str, Any]:
        """返回面向前端的脱敏配置视图。"""
        cfg = self.effective()
        return {
            "has_api_key": bool(cfg["api_key"]),
            "api_key_masked": mask_api_key(cfg["api_key"]),
            "api_key_source": cfg["api_key_source"],
            "base_url": cfg["base_url"],
            "model": cfg["model"],
            "supported_models": list(SUPPORTED_MODELS),
            "permission_mode": cfg["permission_mode"],
            "permission_modes": list(PERMISSION_MODES),
            "max_steps": cfg["max_steps"],
            "temperature": cfg["temperature"],
            "timeout_s": cfg["timeout_s"],
        }

    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        """校验并持久化配置更新。"""
        if not isinstance(patch, dict):
            raise APIError(400, "配置内容必须是 JSON 对象")
        with self._lock:
            next_data = dict(self._data)
            if "base_url" in patch:
                raw_url = str(patch.get("base_url") or DEFAULT_BASE_URL).strip()
                _normalize_completions_url(raw_url)
                next_data["base_url"] = raw_url
            if "model" in patch:
                model = str(patch.get("model") or DEFAULT_MODEL).strip()
                if not model or len(model) > 80:
                    raise APIError(400, "模型名称不能为空且不超过 80 字符")
                next_data["model"] = model
            if "permission_mode" in patch:
                mode = str(patch.get("permission_mode") or "").strip()
                if mode not in PERMISSION_MODES:
                    raise APIError(400, f"权限模式仅支持: {', '.join(PERMISSION_MODES)}")
                next_data["permission_mode"] = mode
            if "max_steps" in patch:
                try:
                    steps = int(patch["max_steps"])
                except (TypeError, ValueError) as exc:
                    raise APIError(400, "最大步数必须是整数") from exc
                if not (1 <= steps <= MAX_ALLOWED_STEPS):
                    raise APIError(400, f"最大步数必须在 1 到 {MAX_ALLOWED_STEPS} 之间")
                next_data["max_steps"] = steps
            if "temperature" in patch:
                try:
                    temp = float(patch["temperature"])
                except (TypeError, ValueError) as exc:
                    raise APIError(400, "温度系数必须是数字") from exc
                if not (0.0 <= temp <= 1.5):
                    raise APIError(400, "温度系数必须在 0.0 到 1.5 之间")
                next_data["temperature"] = round(temp, 2)
            if "timeout_s" in patch:
                try:
                    timeout_s = int(patch["timeout_s"])
                except (TypeError, ValueError) as exc:
                    raise APIError(400, "超时时间必须是整数秒") from exc
                if not (10 <= timeout_s <= 300):
                    raise APIError(400, "超时时间必须在 10 到 300 秒之间")
                next_data["timeout_s"] = timeout_s
            if patch.get("clear_api_key") is True:
                next_data.pop("api_key", None)
            elif "api_key" in patch:
                raw_key = str(patch.get("api_key") or "").strip()
                if raw_key and "****" not in raw_key:
                    next_data["api_key"] = raw_key
            self.path.parent.mkdir(parents=True, exist_ok=True)
            atomic_json(self.path, next_data)
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
            self._data = next_data
        return self.public_view()


class DeepSeekClient:
    """零依赖 DeepSeek（OpenAI Chat Completions 兼容）SSE 流式客户端。"""

    def __init__(self, stream_requester: Callable[..., Iterable[dict[str, Any]]] | None = None) -> None:
        self._custom_requester = stream_requester

    def stream_chat(
        self,
        *,
        api_key: str,
        base_url: str,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.2,
        timeout_s: int = DEFAULT_TIMEOUT_S,
        cancel_event: threading.Event | None = None,
    ) -> Iterable[dict[str, Any]]:
        """发起流式 Chat Completions 请求并逐块产出解析后的 JSON chunk。"""
        if self._custom_requester is not None:
            yield from self._custom_requester(
                api_key=api_key,
                base_url=base_url,
                model=model,
                messages=messages,
                tools=tools,
                temperature=temperature,
                timeout_s=timeout_s,
                cancel_event=cancel_event,
            )
            return

        if not api_key:
            raise APIError(400, "尚未配置 DeepSeek API Key，请在 AI 助手右上角「配置」中填写或设置环境变量 DEEPSEEK_API_KEY")

        endpoint = _normalize_completions_url(base_url)
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        # deepseek-reasoner 不建议传 temperature（部分版本会忽略或报错），普通 chat 模型按配置传递
        if model != "deepseek-reasoner":
            body["temperature"] = temperature
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"

        raw_body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            endpoint,
            data=raw_body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
                "Authorization": f"Bearer {api_key}",
                "User-Agent": "RTDB-AI-Harness/1.0",
            },
        )
        ssl_ctx = ssl.create_default_context()
        try:
            response = urllib.request.urlopen(req, timeout=timeout_s, context=ssl_ctx)
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", errors="replace")[:500]
            except Exception:
                pass
            detail_msg = ""
            try:
                parsed_err = json.loads(err_body)
                if isinstance(parsed_err, dict):
                    err_obj = parsed_err.get("error")
                    if isinstance(err_obj, dict) and err_obj.get("message"):
                        detail_msg = str(err_obj["message"])
            except Exception:
                detail_msg = err_body.strip()
            if exc.code == 401:
                raise APIError(401, f"DeepSeek 鉴权失败（401）：请检查 API Key 是否有效。{detail_msg}".strip()) from exc
            if exc.code == 402:
                raise APIError(402, f"DeepSeek 账户余额不足（402）。{detail_msg}".strip()) from exc
            if exc.code == 429:
                raise APIError(429, f"DeepSeek 请求过于频繁或触发限流（429），请稍后重试。{detail_msg}".strip()) from exc
            raise APIError(502, f"DeepSeek 接口返回 HTTP {exc.code}：{detail_msg or exc.reason}") from exc
        except urllib.error.URLError as exc:
            raise APIError(502, f"无法连接 DeepSeek 接口 ({endpoint})：{exc.reason}") from exc
        except TimeoutError as exc:
            raise APIError(504, f"连接 DeepSeek 超时（>{timeout_s}s）") from exc

        with response:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    return
                raw_line = response.readline()
                if not raw_line:
                    break
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line or line.startswith(":"):
                    continue
                if not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if data_str == "[DONE]":
                    break
                try:
                    chunk = json.loads(data_str)
                except json.JSONDecodeError:
                    continue
                if isinstance(chunk, dict):
                    yield chunk

    def test_connection(self, *, api_key: str, base_url: str, model: str, timeout_s: int = 20) -> dict[str, Any]:
        """发起一次轻量连通性校验，确认 API Key、端点与模型可用。"""
        started = time.perf_counter()
        chunks = self.stream_chat(
            api_key=api_key,
            base_url=base_url,
            model=model,
            messages=[{"role": "user", "content": "请仅回复 OK"}],
            tools=None,
            temperature=0.0,
            timeout_s=min(timeout_s, 30),
        )
        reply_parts: list[str] = []
        usage: dict[str, Any] = {}
        for chunk in chunks:
            if chunk.get("usage"):
                usage = chunk["usage"]
            for choice in chunk.get("choices") or []:
                delta = choice.get("delta") or {}
                if delta.get("content"):
                    reply_parts.append(str(delta["content"]))
        return {
            "ok": True,
            "model": model,
            "base_url": base_url,
            "latency_ms": round((time.perf_counter() - started) * 1000, 1),
            "reply": "".join(reply_parts).strip()[:120] or "OK",
            "usage": usage,
        }


@dataclass
class PendingApproval:
    """Harness 挂起等待人工确认的写/高危工具调用请求。"""

    approval_id: str
    run_id: str
    session_id: str
    client_id: str
    tool: str
    risk_level: str
    summary: str
    arguments: dict[str, Any]
    target: dict[str, str]
    created_at: float = field(default_factory=time.time)
    event: threading.Event = field(default_factory=threading.Event)
    decision: str | None = None  # "approve" | "reject"
    reason: str = ""

    def to_payload(self) -> dict[str, Any]:
        return {
            "approval_id": self.approval_id,
            "run_id": self.run_id,
            "session_id": self.session_id,
            "client_id": self.client_id,
            "tool": self.tool,
            "risk_level": self.risk_level,
            "summary": self.summary,
            "arguments": browser_value(self.arguments),
            "target": self.target,
            "created_at": self.created_at,
        }


@dataclass
class AgentRun:
    """一次流式 Agent Harness 执行实例，维护事件队列、取消令牌与实时插入指令队列。"""

    run_id: str
    session_id: str
    client_id: str = "default"
    events: queue.Queue[dict[str, Any] | None] = field(default_factory=queue.Queue)
    cancel_event: threading.Event = field(default_factory=threading.Event)
    steer_queue: queue.Queue[str] = field(default_factory=queue.Queue)
    applied_steers: list[str] = field(default_factory=list)
    finished: bool = False

    def emit(self, event_type: str, data: dict[str, Any]) -> None:
        self.events.put({"event": event_type, "data": browser_value(data)})

    def drain_steers(self) -> list[str]:
        items: list[str] = []
        while True:
            try:
                val = self.steer_queue.get_nowait()
            except queue.Empty:
                break
            cleaned = str(val or "").strip()
            if cleaned:
                items.append(cleaned)
        return items

    def close(self) -> None:
        if not self.finished:
            self.finished = True
            self.events.put(None)


class AgentHarness:
    """面向 RTDB 的 DeepSeek Agent Harness（上下文工程 + 工具编排 + 安全门禁 + 循环预算）。"""

    def __init__(
        self,
        workspaces,
        client: DeepSeekClient,
        *,
        mcp_readonly: bool = False,
    ) -> None:
        self.workspaces = workspaces
        self.client = client
        self.mcp_readonly = bool(mcp_readonly)
        # Harness 自身持有一套工具实例，是否允许写入由每次会话的权限模式与服务端 --mcp-readonly 共同约束
        self.toolset = RTDBMCPToolset(workspaces, readonly=bool(mcp_readonly), tool_prefix="rtdb_")

    def _effective_permission_mode(self, requested_mode: str) -> str:
        if self.mcp_readonly:
            return "readonly"
        return requested_mode if requested_mode in PERMISSION_MODES else "supervised"

    def _classify_tool_risk(self, tool_name: str, args: dict[str, Any]) -> str:
        """动态判定单次工具调用的实际风险等级（read / write / high_risk）。"""
        spec = self.toolset._tools.get(tool_name)
        if spec is None:
            return "high_risk"
        if spec.get("_read_only"):
            return "read"
        # 对 rtdb_execute_sql：纯 SELECT / WITH / EXPLAIN 视为只读查询，写语句视为高危
        if tool_name == "rtdb_execute_sql":
            sql = args.get("sql", "")
            if is_readonly_sql_statement(sql):
                return "read"
            return "high_risk"
        return str(spec.get("_risk_level") or "write")

    def _build_openai_tools(self, permission_mode: str) -> list[dict[str, Any]]:
        """将 RTDBMCPToolset 转换为 DeepSeek Function Calling 工具定义。"""
        tools_payload: list[dict[str, Any]] = []
        for spec in self.toolset.list_tools():
            name = spec["name"]
            annotations = spec.get("annotations") or {}
            is_read = bool(annotations.get("readOnlyHint"))
            if permission_mode == "readonly" and not is_read and name != "rtdb_execute_sql":
                continue
            desc = spec["description"]
            if permission_mode == "readonly" and name == "rtdb_execute_sql":
                desc = "【只读】执行单条 SELECT / WITH 只读 SQL 分析查询（当前处于只读模式，禁止写语句）。"
            tools_payload.append({
                "type": "function",
                "function": {
                    "name": name,
                    "description": desc,
                    "parameters": spec["inputSchema"],
                },
            })
        return tools_payload

    def _inspect_ui_context_schema(self, ui_context: dict[str, Any]) -> str:
        """主动读取当前前端绑定表的简要字段结构，注入到 System Prompt 减少无效探测轮次。"""
        ws = str(ui_context.get("workspace") or "").strip()
        db = str(ui_context.get("database") or "").strip()
        table = str(ui_context.get("table") or "").strip()
        if not db or not table:
            return ""
        try:
            res = self.toolset.call_tool("rtdb_get_schema", {"workspace": ws, "database": db, "table": table})
            if res.get("isError"):
                return ""
            sc = res.get("structuredContent") or {}
            definition = sc.get("definition") or {}
            head = definition.get("head") or {}
            columns = definition.get("columns") or []
            if not columns:
                return ""
            col_lines = []
            for col in columns[:40]:
                eng = col.get("eng_name", "")
                chn = col.get("chn_name", "")
                dtype = col.get("data_type", "")
                pk = " [PK]" if col.get("primary_key") else ""
                opts = col.get("display_options")
                opt_txt = f" 选项:{opts}" if opts else ""
                col_lines.append(f"  - {eng} ({chn}): {dtype}{pk}{opt_txt}")
            if len(columns) > 40:
                col_lines.append(f"  - ... 共 {len(columns)} 列，完整结构可调用 rtdb_get_schema")
            return (
                f"当前表 `{table}`（{head.get('chn_name') or table}，共 {len(columns)} 列）字段速览：\n"
                + "\n".join(col_lines)
            )
        except Exception:
            return ""

    def _build_system_prompt(self, ui_context: dict[str, Any], permission_mode: str) -> str:
        ws = str(ui_context.get("workspace") or "").strip() or "."
        db = str(ui_context.get("database") or "").strip()
        table = str(ui_context.get("table") or "").strip()
        current_sql = str(ui_context.get("sql") or "").strip()
        selected_count = ui_context.get("selected_count") or 0
        lang = str(ui_context.get("lang") or "zh-CN")

        mode_desc = {
            "readonly": "只读巡检（禁止任何写操作，仅允许查询、执行计划分析、体检与日志排查）",
            "supervised": "读写受控（只读自动执行；任何写入或高危操作将自动提交给用户在弹窗中审批确认后执行）",
            "auto_write": "自动普通写（只读和普通写自动执行；高危写/删/改结构操作仍强制人工审批）",
        }[permission_mode]

        lang_hint = {
            "en-US": "Reply in concise, accurate English.",
            "ru-RU": "Отвечай кратко и точно на русском языке.",
        }.get(lang, "请使用简洁、直接、工程化的简体中文回复，不废话不堆砌套话。")

        context_lines = [
            f"- 当前工作区 workspace: `{ws}`",
            f"- 当前数据库 database: `{db or '（尚未选择）'}`",
            f"- 当前数据表 table: `{table or '（尚未选择）'}`",
            f"- 当前已选行数: {selected_count}",
        ]
        if current_sql:
            context_lines.append(f"- 当前 SQL 输入框语句: `{current_sql[:400]}`")

        schema_preview = self._inspect_ui_context_schema(ui_context)
        if schema_preview:
            context_lines.append(schema_preview)

        return (
            "你是嵌入在 RTDB 实时数据库 Web 管理终端中的实用工程 AI 助手，运行在 Agent Harness 安全控制框架下。\n"
            f"{lang_hint}\n\n"
            "【当前界面实时上下文】\n"
            + "\n".join(context_lines)
            + "\n\n"
            f"【当前 Harness 安全模式】{mode_desc}\n\n"
            "【实用工作规范】\n"
            "1. 优先用工具获取真实数据再下结论，绝不凭空编造表名、字段名或数值。\n"
            "2. 涉及当前库/当前表的问题，直接利用上述上下文和工具查询，无需反复向用户索要已提供的库名或表名。\n"
            "3. 编写查询 SQL 时，务必使用标准 ```sql 代码块展示可复用的 SQL（前端会自动附加「填入 SQL 栏 / 立即执行」按钮），并严格遵守单条 SQL 规则（禁止分号拼接多语句）。\n"
            "4. 修改记录前必须先查出目标记录的 `ref.key` 与 `ref.version` 再调用 `rtdb_edit_cells`；修改表结构前务必先调用 `rtdb_preview_schema_change` 校验通过，再发起 `rtdb_update_schema`。\n"
            "5. 若工具调用被用户拒绝或被只读策略拦截，应尊重决定，改为给出清晰的操作建议或可供复制的 SQL，不要反复强行重试同一被拒操作。\n"
            "6. 结论先行：给出数据统计、异常行主键、根因定位和可执行建议，必要时用精简 Markdown 表格展示关键数据。"
        )

    def _autofill_context_args(self, tool_name: str, args: dict[str, Any], ui_context: dict[str, Any]) -> dict[str, Any]:
        """当模型省略当前上下文的 workspace/database/table 参数时自动补全，提升一次成功率。"""
        spec = self.toolset._tools.get(tool_name)
        if spec is None:
            return dict(args)
        props = (spec.get("inputSchema") or {}).get("properties") or {}
        filled = dict(args)
        ws = str(ui_context.get("workspace") or "").strip()
        db = str(ui_context.get("database") or "").strip()
        table = str(ui_context.get("table") or "").strip()
        if "workspace" in props and ("workspace" not in filled or filled.get("workspace") in (None, "")) and ws:
            filled["workspace"] = ws
        if "database" in props and not filled.get("database") and db:
            filled["database"] = db
        if "table" in props and not filled.get("table") and table:
            filled["table"] = table
        return filled

    @staticmethod
    def _summarize_tool_call(tool_name: str, args: dict[str, Any]) -> str:
        target = " / ".join(p for p in [str(args.get("database") or ""), str(args.get("table") or "")] if p)
        if tool_name == "rtdb_execute_sql":
            sql_preview = str(args.get("sql") or "").strip().replace("\n", " ")[:90]
            return f"执行 SQL: {sql_preview}"
        if tool_name == "rtdb_clear_table":
            return f"清空表 {target or '(未指定)'}"
        if tool_name == "rtdb_delete_rows":
            cnt = len(args.get("keys") or [])
            return f"删除 {target} 中的 {cnt} 条记录"
        if tool_name == "rtdb_delete_empty_table":
            return f"删除空表结构 {target}"
        if tool_name == "rtdb_update_schema":
            return f"变更表结构与索引 {target}"
        if tool_name == "rtdb_edit_cells":
            cnt = len(args.get("changes") or []) + len(args.get("inserts") or [])
            return f"批量提交 {target} 的 {cnt} 项编辑"
        if tool_name == "rtdb_insert_rows":
            cnt = len(args.get("rows") or [])
            return f"向 {target} 新增 {cnt} 条记录"
        return f"调用 {tool_name}" + (f" ({target})" if target else "")

    def execute_run(
        self,
        *,
        run: AgentRun,
        session_messages: list[dict[str, Any]],
        user_text: str,
        ui_context: dict[str, Any],
        config: dict[str, Any],
        register_approval: Callable[[PendingApproval], None],
        unregister_approval: Callable[[str], None],
        on_history_commit: Callable[[list[dict[str, Any]]], None],
    ) -> None:
        """在后台线程中运行完整多步 Harness 循环并向 run.events 推送 SSE 事件。"""
        started = time.perf_counter()
        permission_mode = self._effective_permission_mode(str(config.get("permission_mode") or "supervised"))
        model = str(config.get("model") or DEFAULT_MODEL)
        base_url = str(config.get("base_url") or DEFAULT_BASE_URL)
        api_key = str(config.get("api_key") or "")
        max_steps = max(1, min(MAX_ALLOWED_STEPS, int(config.get("max_steps") or DEFAULT_MAX_STEPS)))
        temperature = float(config.get("temperature", 0.2))
        timeout_s = int(config.get("timeout_s") or DEFAULT_TIMEOUT_S)

        tools_schema = self._build_openai_tools(permission_mode)
        system_prompt = self._build_system_prompt(ui_context, permission_mode)

        # 构造本次调用的消息列表（不修改旧历史，成功后统一提交）
        working_messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
        working_messages.extend(session_messages[-MAX_SESSION_MESSAGES:])
        working_messages.append({"role": "user", "content": user_text})

        new_history_entries: list[dict[str, Any]] = [{"role": "user", "content": user_text}]
        total_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        tool_call_count = 0
        consecutive_error_sig = ""
        consecutive_error_count = 0
        final_answer_text = ""

        def _consume_steers(cur_step: int) -> list[str]:
            """消费用户运行中插入的补充/修正指令并注入上下文。"""
            injected = run.drain_steers()
            if not injected:
                return []
            run.applied_steers.extend(injected)
            joined = "\n".join(f"- {item}" for item in injected)
            working_messages.append({
                "role": "user",
                "content": f"【执行中补充/修正指令】请立即结合以下新增要求调整并继续完成当前任务：\n{joined}",
            })
            new_history_entries.append({"role": "user", "content": f"↳ {joined}"})
            run.emit("steer_injected", {
                "step": cur_step,
                "steers": injected,
                "total_steers": len(run.applied_steers),
            })
            run.emit("status", {
                "stage": "steered",
                "step": cur_step,
                "max_steps": max_steps,
                "message": f"已注入 {len(injected)} 条补充指令，继续执行…",
            })
            return injected

        run.emit("meta", {
            "run_id": run.run_id,
            "session_id": run.session_id,
            "model": model,
            "permission_mode": permission_mode,
            "max_steps": max_steps,
            "tools_count": len(tools_schema),
        })

        try:
            step = 0
            while step < max_steps:
                step += 1
                if run.cancel_event.is_set():
                    run.emit("status", {"stage": "cancelled", "step": step, "message": "已中止当前生成"})
                    break

                run.emit("status", {
                    "stage": "thinking",
                    "step": step,
                    "max_steps": max_steps,
                    "message": f"第 {step}/{max_steps} 步：模型推理中…",
                })

                content_parts: list[str] = []
                reasoning_parts: list[str] = []
                tool_calls_acc: dict[int, dict[str, Any]] = {}
                step_usage: dict[str, Any] = {}

                for chunk in self.client.stream_chat(
                    api_key=api_key,
                    base_url=base_url,
                    model=model,
                    messages=working_messages,
                    tools=tools_schema,
                    temperature=temperature,
                    timeout_s=timeout_s,
                    cancel_event=run.cancel_event,
                ):
                    if run.cancel_event.is_set():
                        break
                    if isinstance(chunk.get("usage"), dict):
                        step_usage = chunk["usage"]
                    for choice in chunk.get("choices") or []:
                        delta = choice.get("delta") or {}
                        r_text = delta.get("reasoning_content")
                        if r_text:
                            reasoning_parts.append(str(r_text))
                            run.emit("reasoning", {"step": step, "delta": str(r_text)})
                        c_text = delta.get("content")
                        if c_text:
                            content_parts.append(str(c_text))
                            run.emit("delta", {"step": step, "delta": str(c_text)})
                        for tc in delta.get("tool_calls") or []:
                            idx = int(tc.get("index", 0))
                            entry = tool_calls_acc.setdefault(idx, {
                                "id": "",
                                "type": "function",
                                "function": {"name": "", "arguments": ""},
                            })
                            if tc.get("id"):
                                entry["id"] = str(tc["id"])
                            fn = tc.get("function") or {}
                            if fn.get("name"):
                                entry["function"]["name"] += str(fn["name"])
                            if fn.get("arguments"):
                                entry["function"]["arguments"] += str(fn["arguments"])

                for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
                    if isinstance(step_usage.get(k), int):
                        total_usage[k] += step_usage[k]

                if run.cancel_event.is_set():
                    run.emit("status", {"stage": "cancelled", "step": step, "message": "已中止当前生成"})
                    break

                assistant_text = "".join(content_parts)
                reasoning_text = "".join(reasoning_parts)
                ordered_tool_calls = [tool_calls_acc[i] for i in sorted(tool_calls_acc.keys())]
                for pos, tc in enumerate(ordered_tool_calls):
                    if not tc["id"]:
                        tc["id"] = f"call_{step}_{pos}_{uuid.uuid4().hex[:8]}"

                assistant_msg: dict[str, Any] = {"role": "assistant", "content": assistant_text}
                if reasoning_text:
                    assistant_msg["reasoning_content"] = reasoning_text
                if ordered_tool_calls:
                    assistant_msg["tool_calls"] = ordered_tool_calls
                working_messages.append(assistant_msg)

                # 若模型未发起工具调用：先检查是否有刚刚插入的补充指令，有则继续下一轮落实
                if not ordered_tool_calls:
                    pending_steers = _consume_steers(step)
                    if pending_steers and step < MAX_ALLOWED_STEPS:
                        if step >= max_steps:
                            max_steps = min(MAX_ALLOWED_STEPS, step + 2)
                        continue
                    final_answer_text = assistant_text
                    new_history_entries.append({"role": "assistant", "content": assistant_text})
                    break

                # 执行本步工具调用（逐个经由 Harness Safety Gate 与 Budget 控制）
                hit_circuit_breaker = False
                for tc in ordered_tool_calls:
                    if run.cancel_event.is_set():
                        break
                    tool_call_count += 1
                    tc_id = tc["id"]
                    tool_name = tc["function"]["name"].strip()
                    raw_args = tc["function"]["arguments"].strip()
                    parsed_args: dict[str, Any] = {}
                    parse_error: str | None = None
                    if raw_args:
                        try:
                            val = json.loads(raw_args)
                            if isinstance(val, dict):
                                parsed_args = val
                            else:
                                parse_error = "工具参数必须是 JSON 对象"
                        except json.JSONDecodeError as exc:
                            parse_error = f"工具参数 JSON 解析失败: {exc}"

                    filled_args = self._autofill_context_args(tool_name, parsed_args, ui_context) if not parse_error else parsed_args
                    risk_level = self._classify_tool_risk(tool_name, filled_args)
                    summary = self._summarize_tool_call(tool_name, filled_args)

                    run.emit("tool_start", {
                        "step": step,
                        "call_id": tc_id,
                        "tool": tool_name,
                        "risk_level": risk_level,
                        "summary": summary,
                        "arguments": filled_args,
                    })

                    tool_started = time.perf_counter()
                    tool_is_error = False
                    tool_output_text = ""

                    if parse_error:
                        tool_is_error = True
                        tool_output_text = json.dumps({"error": parse_error}, ensure_ascii=False)
                    elif tool_name not in self.toolset._tools:
                        tool_is_error = True
                        tool_output_text = json.dumps({"error": f"未知工具: {tool_name}"}, ensure_ascii=False)
                    elif permission_mode == "readonly" and risk_level != "read":
                        tool_is_error = True
                        tool_output_text = json.dumps({
                            "error": f"当前 Harness 处于「只读巡检」模式，已拦截写操作工具 {tool_name}。",
                            "blocked_by": "readonly_policy",
                        }, ensure_ascii=False)
                    else:
                        # 判断是否需要人工审批（HITL Safety Gate）
                        need_approval = (
                            (permission_mode == "supervised" and risk_level in ("write", "high_risk"))
                            or (permission_mode == "auto_write" and risk_level == "high_risk")
                        )
                        approved = True
                        reject_reason = ""
                        if need_approval:
                            approval = PendingApproval(
                                approval_id=uuid.uuid4().hex[:16],
                                run_id=run.run_id,
                                session_id=run.session_id,
                                client_id=run.client_id,
                                tool=tool_name,
                                risk_level=risk_level,
                                summary=summary,
                                arguments=filled_args,
                                target={
                                    "workspace": str(filled_args.get("workspace") or ui_context.get("workspace") or ""),
                                    "database": str(filled_args.get("database") or ui_context.get("database") or ""),
                                    "table": str(filled_args.get("table") or ui_context.get("table") or ""),
                                },
                            )
                            register_approval(approval)
                            run.emit("approval_required", approval.to_payload())
                            try:
                                deadline = time.monotonic() + APPROVAL_TIMEOUT_S
                                while not approval.event.is_set():
                                    if run.cancel_event.is_set():
                                        approved = False
                                        reject_reason = "用户中止了本次任务"
                                        break
                                    remaining = deadline - time.monotonic()
                                    if remaining <= 0:
                                        approved = False
                                        reject_reason = f"等待人工审批超时（>{int(APPROVAL_TIMEOUT_S)}s）"
                                        break
                                    approval.event.wait(timeout=min(0.25, remaining))
                                if approval.event.is_set():
                                    approved = approval.decision == "approve"
                                    reject_reason = approval.reason or ("用户拒绝执行该写操作" if not approved else "")
                            finally:
                                unregister_approval(approval.approval_id)
                            run.emit("approval_resolved", {
                                "approval_id": approval.approval_id,
                                "call_id": tc_id,
                                "tool": tool_name,
                                "decision": "approve" if approved else "reject",
                                "reason": reject_reason,
                            })

                        if not approved:
                            tool_is_error = True
                            tool_output_text = json.dumps({
                                "error": reject_reason or "用户拒绝执行该操作",
                                "rejected_by_user": True,
                            }, ensure_ascii=False)
                        else:
                            # 真正执行 RTDB MCP 工具（带沙箱、乐观锁与审计）
                            if self.mcp_readonly and risk_level != "read":
                                tool_is_error = True
                                tool_output_text = json.dumps({
                                    "error": "服务端已启用 --mcp-readonly，禁止一切写操作",
                                }, ensure_ascii=False)
                            else:
                                exec_args = dict(filled_args)
                                if permission_mode == "readonly" and tool_name == "rtdb_execute_sql":
                                    exec_args["_force_readonly"] = True
                                call_res = self.toolset.call_tool(tool_name, exec_args)
                                tool_is_error = bool(call_res.get("isError"))
                                parts_txt = [
                                    str(item.get("text") or "")
                                    for item in (call_res.get("content") or [])
                                    if isinstance(item, dict)
                                ]
                                tool_output_text = "\n".join(parts_txt)
                                # 若写操作成功，通知前端实时刷新界面对应区域
                                if not tool_is_error and risk_level != "read":
                                    scope = _REFRESH_SCOPE_BY_TOOL.get(tool_name)
                                    if scope:
                                        run.emit("ui_refresh", {
                                            "scope": scope,
                                            "tool": tool_name,
                                            "workspace": str(filled_args.get("workspace") or ""),
                                            "database": str(filled_args.get("database") or ""),
                                            "table": str(filled_args.get("table") or ""),
                                        })

                    tool_ms = round((time.perf_counter() - tool_started) * 1000, 1)
                    clipped_output, was_truncated = _truncate_text(tool_output_text, TOOL_OUTPUT_MAX_CHARS)

                    run.emit("tool_result", {
                        "step": step,
                        "call_id": tc_id,
                        "tool": tool_name,
                        "risk_level": risk_level,
                        "is_error": tool_is_error,
                        "duration_ms": tool_ms,
                        "truncated": was_truncated,
                        "preview": clipped_output[:2400],
                    })

                    working_messages.append({
                        "role": "tool",
                        "tool_call_id": tc_id,
                        "content": clipped_output,
                    })

                    # 连续同类错误熔断检测
                    if tool_is_error:
                        sig = f"{tool_name}:{clipped_output[:160]}"
                        if sig == consecutive_error_sig:
                            consecutive_error_count += 1
                        else:
                            consecutive_error_sig = sig
                            consecutive_error_count = 1
                        if consecutive_error_count >= 3:
                            hit_circuit_breaker = True
                            break
                    else:
                        consecutive_error_sig = ""
                        consecutive_error_count = 0

                if hit_circuit_breaker:
                    notice = "\n\n（Harness 熔断保护：同一工具连续 3 次返回相同错误，已提前停止循环，请根据上方报错调整参数或 SQL。）"
                    try:
                        rlog = getattr(self.workspaces.default.sqlite_manager, 'runtime_log', None)
                        if rlog is not None:
                            rlog.log('WARNING', 'ai', 'circuit_breaker', f'AI Harness 触发熔断保护 sig={consecutive_error_sig}', details={'run_id': run.run_id, 'step': step})
                    except Exception:
                        pass
                    run.emit("delta", {"step": step, "delta": notice})
                    final_answer_text = (assistant_text + notice).strip()
                    new_history_entries.append({"role": "assistant", "content": final_answer_text})
                    break

                # 工具执行完毕后立即消费用户插入的补充/修正指令，供下一步推理感知
                injected_after_tools = _consume_steers(step)
                if injected_after_tools and step >= max_steps and step < MAX_ALLOWED_STEPS:
                    max_steps = min(MAX_ALLOWED_STEPS, step + 2)

                if step == max_steps:
                    notice = f"\n\n（Harness 步数预算已达上限 {max_steps} 步；如需继续深入排查，可直接输入「继续」。）"
                    run.emit("delta", {"step": step, "delta": notice})
                    final_answer_text = (assistant_text + notice).strip()
                    new_history_entries.append({"role": "assistant", "content": final_answer_text})
                    break

            if not run.cancel_event.is_set() and len(new_history_entries) >= 2:
                # 仅保存精简的 user / final assistant 对话进入跨轮记忆，避免巨型 tool JSON 拖垮后续轮次
                on_history_commit(new_history_entries)

            run.emit("done", {
                "run_id": run.run_id,
                "session_id": run.session_id,
                "model": model,
                "permission_mode": permission_mode,
                "tool_calls": tool_call_count,
                "usage": total_usage,
                "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                "cancelled": run.cancel_event.is_set(),
                "reply_chars": len(final_answer_text),
                "steers": list(run.applied_steers),
            })
        except APIError as exc:
            try:
                rlog = getattr(self.workspaces.default.sqlite_manager, 'runtime_log', None)
                if rlog is not None:
                    rlog.log('WARNING', 'ai', 'api_error', f'AI Harness 接口异常：{exc.message}', details={'run_id': run.run_id, 'status': exc.status})
            except Exception:
                pass
            run.emit("error", {"status": exc.status, "error": exc.message})
        except Exception as exc:
            try:
                rlog = getattr(self.workspaces.default.sqlite_manager, 'runtime_log', None)
                if rlog is not None:
                    rlog.log('ERROR', 'ai', 'harness_error', 'AI Harness 执行异常', details={'run_id': run.run_id}, exc=exc)
            except Exception:
                pass
            run.emit("error", {"status": 500, "error": f"Harness 执行异常: {exc}"})
        finally:
            run.close()


class AIAssistantService:
    """挂载在 SQLiteHTTPServer 上的 AI 助手服务门面（配置 + 会话 + 运行态 + 审批表）。"""

    def __init__(
        self,
        workspaces,
        config_path: Path,
        *,
        mcp_readonly: bool = False,
        stream_requester: Callable[..., Iterable[dict[str, Any]]] | None = None,
    ) -> None:
        self.config_store = AIConfigStore(config_path)
        self.client = DeepSeekClient(stream_requester=stream_requester)
        self.harness = AgentHarness(workspaces, self.client, mcp_readonly=mcp_readonly)
        self.mcp_readonly = bool(mcp_readonly)
        self._lock = threading.Lock()
        self._sessions: dict[str, dict[str, Any]] = {}
        self._runs: dict[str, AgentRun] = {}
        self._approvals: dict[str, PendingApproval] = {}
        self._max_concurrent_runs = MAX_CONCURRENT_RUNS
        self._max_runs_per_client = MAX_RUNS_PER_CLIENT

    def get_config(self) -> dict[str, Any]:
        view = self.config_store.public_view()
        view["server_mcp_readonly"] = self.mcp_readonly
        view["tools_count"] = len(self.harness.toolset.list_tools())
        view["high_risk_tools"] = self.harness.toolset.high_risk_tools()
        with self._lock:
            view["active_runs"] = len(self._runs)
        view["max_concurrent_runs"] = self._max_concurrent_runs
        return view

    def update_config(self, payload: dict[str, Any]) -> dict[str, Any]:
        view = self.config_store.update(payload)
        view["server_mcp_readonly"] = self.mcp_readonly
        view["tools_count"] = len(self.harness.toolset.list_tools())
        view["high_risk_tools"] = self.harness.toolset.high_risk_tools()
        return view

    def test_connection(self, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        eff = self.config_store.effective()
        patch = payload if isinstance(payload, dict) else {}
        api_key = str(patch.get("api_key") or "").strip()
        if not api_key or "****" in api_key:
            api_key = eff["api_key"]
        base_url = str(patch.get("base_url") or eff["base_url"]).strip()
        model = str(patch.get("model") or eff["model"]).strip()
        return self.client.test_connection(
            api_key=api_key,
            base_url=base_url,
            model=model,
            timeout_s=int(eff["timeout_s"]),
        )

    def list_sessions(self, client_id: str | None = None) -> list[dict[str, Any]]:
        cid = normalize_client_id(client_id) if client_id else None
        with self._lock:
            items = [
                {
                    "session_id": sid,
                    "client_id": s.get("client_id", "default"),
                    "title": s["title"],
                    "message_count": len(s["messages"]),
                    "updated_at": s["updated_at"],
                }
                for sid, s in self._sessions.items()
                if cid is None or s.get("client_id") == cid
            ]
        items.sort(key=lambda item: item["updated_at"], reverse=True)
        return items

    def create_session(self, title: str = "", *, client_id: str = "default") -> dict[str, Any]:
        cid = normalize_client_id(client_id)
        sid = uuid.uuid4().hex[:16]
        now = time.time()
        with self._lock:
            if len(self._sessions) >= MAX_SESSIONS:
                oldest = min(self._sessions.items(), key=lambda kv: kv[1]["updated_at"])[0]
                self._sessions.pop(oldest, None)
            self._sessions[sid] = {
                "client_id": cid,
                "title": title.strip()[:60] or "新会话",
                "messages": [],
                "created_at": now,
                "updated_at": now,
            }
        return {"session_id": sid, "client_id": cid, "title": self._sessions[sid]["title"], "message_count": 0, "updated_at": now}

    def delete_session(self, session_id: str, *, client_id: str | None = None) -> dict[str, Any]:
        cid = normalize_client_id(client_id) if client_id else None
        with self._lock:
            existing = self._sessions.get(session_id)
            if existing is None:
                return {"ok": True, "deleted": False, "session_id": session_id}
            if cid is not None and existing.get("client_id") not in (cid, None, "default"):
                raise APIError(403, "无权删除其他客户端的会话")
            self._sessions.pop(session_id, None)
        return {"ok": True, "deleted": True, "session_id": session_id}

    def _get_or_create_session(
        self,
        session_id: str | None,
        user_text: str,
        *,
        client_id: str = "default",
    ) -> tuple[str, list[dict[str, Any]]]:
        cid = normalize_client_id(client_id)
        now = time.time()
        with self._lock:
            if session_id and session_id in self._sessions:
                sess = self._sessions[session_id]
                # 严防多端串台：若传入的 session_id 归属其他客户端，自动为其开辟独立新会话
                if sess.get("client_id") == cid:
                    sess["updated_at"] = now
                    if sess["title"] == "新会话" and user_text.strip():
                        sess["title"] = user_text.strip().splitlines()[0][:48]
                    return session_id, list(sess["messages"])
            sid = (
                session_id
                if (session_id and session_id not in self._sessions and re.fullmatch(r"[A-Za-z0-9_-]{4,40}", session_id))
                else uuid.uuid4().hex[:16]
            )
            if len(self._sessions) >= MAX_SESSIONS:
                oldest = min(self._sessions.items(), key=lambda kv: kv[1]["updated_at"])[0]
                self._sessions.pop(oldest, None)
            self._sessions[sid] = {
                "client_id": cid,
                "title": user_text.strip().splitlines()[0][:48] or "新会话",
                "messages": [],
                "created_at": now,
                "updated_at": now,
            }
            return sid, []

    def start_chat_run(self, payload: dict[str, Any], *, client_id: str | None = None) -> AgentRun:
        """校验入参、检查多人并发隔离额度、创建后台 Harness 执行线程并返回 AgentRun。"""
        message = str(payload.get("message") or "").strip()
        if not message:
            raise APIError(400, "消息内容不能为空")
        if len(message) > 20_000:
            raise APIError(400, "单次消息长度不能超过 20000 字符")

        cid = normalize_client_id(client_id or payload.get("client_id"))

        eff = self.config_store.effective()
        if payload.get("model"):
            eff["model"] = str(payload["model"]).strip()
        if payload.get("permission_mode"):
            mode = str(payload["permission_mode"]).strip()
            if mode not in PERMISSION_MODES:
                raise APIError(400, f"无效的权限模式: {mode}")
            eff["permission_mode"] = mode
        if payload.get("max_steps") is not None:
            try:
                eff["max_steps"] = max(1, min(MAX_ALLOWED_STEPS, int(payload["max_steps"])))
            except (TypeError, ValueError) as exc:
                raise APIError(400, "max_steps 必须是整数") from exc
        if payload.get("temperature") is not None:
            try:
                eff["temperature"] = max(0.0, min(1.5, float(payload["temperature"])))
            except (TypeError, ValueError) as exc:
                raise APIError(400, "temperature 必须是数字") from exc

        ui_context = payload.get("context") if isinstance(payload.get("context"), dict) else {}
        session_id, history = self._get_or_create_session(
            str(payload.get("session_id") or "").strip() or None,
            message,
            client_id=cid,
        )

        run_id = uuid.uuid4().hex[:16]
        run = AgentRun(run_id=run_id, session_id=session_id, client_id=cid)
        with self._lock:
            if len(self._runs) >= self._max_concurrent_runs:
                raise APIError(429, f"当前并发 AI 任务已达上限（{self._max_concurrent_runs}），请稍候重试")
            client_active = sum(1 for r in self._runs.values() if r.client_id == cid)
            if cid != "default" and client_active >= self._max_runs_per_client:
                raise APIError(429, "当前客户端已有正在执行的任务，请等待完成或加入排队序列")
            self._runs[run_id] = run

        def _register_approval(item: PendingApproval) -> None:
            with self._lock:
                self._approvals[item.approval_id] = item

        def _unregister_approval(approval_id: str) -> None:
            with self._lock:
                self._approvals.pop(approval_id, None)

        def _commit_history(entries: list[dict[str, Any]]) -> None:
            with self._lock:
                sess = self._sessions.get(session_id)
                if sess is not None:
                    sess["messages"].extend(entries)
                    if len(sess["messages"]) > MAX_SESSION_MESSAGES:
                        sess["messages"] = sess["messages"][-MAX_SESSION_MESSAGES:]
                    sess["updated_at"] = time.time()

        def _worker() -> None:
            try:
                self.harness.execute_run(
                    run=run,
                    session_messages=history,
                    user_text=message,
                    ui_context=ui_context,
                    config=eff,
                    register_approval=_register_approval,
                    unregister_approval=_unregister_approval,
                    on_history_commit=_commit_history,
                )
            finally:
                with self._lock:
                    self._runs.pop(run_id, None)

        thread = threading.Thread(target=_worker, name=f"rtdb-ai-{run_id[:8]}", daemon=True)
        thread.start()
        return run

    def resolve_approval(
        self,
        approval_id: str,
        decision: str,
        reason: str = "",
        *,
        client_id: str | None = None,
    ) -> dict[str, Any]:
        if decision not in ("approve", "reject"):
            raise APIError(400, "decision 必须是 approve 或 reject")
        cid = normalize_client_id(client_id) if client_id else None
        with self._lock:
            item = self._approvals.get(approval_id)
        if item is None:
            raise APIError(404, "审批请求不存在或已过期")
        if cid is not None and item.client_id not in (cid, "default"):
            raise APIError(403, "无权操作其他客户端的审批请求")
        item.decision = decision
        item.reason = str(reason or "").strip()[:200]
        item.event.set()
        return {"ok": True, "approval_id": approval_id, "decision": decision}

    def steer_run(self, run_id: str, text: str, *, client_id: str | None = None) -> dict[str, Any]:
        """向正在执行中的 AgentRun 注入补充/修正指令；若任务已结束返回 injected=False。"""
        cleaned = str(text or "").strip()
        if not cleaned:
            raise APIError(400, "插入指令内容不能为空")
        if len(cleaned) > 8000:
            raise APIError(400, "单次插入指令不能超过 8000 字符")
        cid = normalize_client_id(client_id) if client_id else None
        with self._lock:
            run = self._runs.get(run_id)
        if run is None or run.finished or run.cancel_event.is_set():
            return {"ok": True, "injected": False, "run_id": run_id}
        if cid is not None and run.client_id not in (cid, "default"):
            raise APIError(403, "无权向其他客户端的任务插入指令")
        run.steer_queue.put(cleaned)
        return {"ok": True, "injected": True, "run_id": run_id}

    def cancel_run(self, run_id: str, *, client_id: str | None = None) -> dict[str, Any]:
        cid = normalize_client_id(client_id) if client_id else None
        with self._lock:
            run = self._runs.get(run_id)
        if run is None:
            return {"ok": True, "cancelled": False, "run_id": run_id}
        if cid is not None and run.client_id not in (cid, "default"):
            raise APIError(403, "无权中止其他客户端的任务")
        run.cancel_event.set()
        # 唤醒该 run 下的所有挂起审批，避免线程卡死
        with self._lock:
            pending = [a for a in self._approvals.values() if a.run_id == run_id]
        for a in pending:
            a.decision = "reject"
            a.reason = "用户中止了本次任务"
            a.event.set()
        return {"ok": True, "cancelled": True, "run_id": run_id}

    def close(self) -> None:
        with self._lock:
            runs = list(self._runs.values())
            approvals = list(self._approvals.values())
        for r in runs:
            r.cancel_event.set()
        for a in approvals:
            a.decision = "reject"
            a.reason = "服务正在关闭"
            a.event.set()


def handle_ai_http_request(handler, method: str, parts: list[str]) -> bool:
    """将 /api/ai/* HTTP 路由分发到 SQLiteHTTPServer.ai_service。"""
    if len(parts) < 3 or parts[0] != "api" or parts[1] != "ai":
        return False
    ai_service: AIAssistantService | None = getattr(handler.server, "ai_service", None)
    if ai_service is None:
        raise APIError(503, "AI 助手服务未启用")

    header_cid = (handler.headers.get("X-AI-Client-Id") or "").strip() or None
    action = parts[2]
    if method == "GET" and len(parts) == 3 and action == "config":
        handler._send_json(200, ai_service.get_config())
        return True
    if method == "PUT" and len(parts) == 3 and action == "config":
        handler._send_json(200, ai_service.update_config(handler._body()))
        return True
    if method == "POST" and len(parts) == 3 and action == "test":
        handler._send_json(200, ai_service.test_connection(handler._body(optional=True)))
        return True
    if method == "GET" and len(parts) == 3 and action == "sessions":
        handler._send_json(200, {"sessions": ai_service.list_sessions(client_id=header_cid)})
        return True
    if method == "POST" and len(parts) == 3 and action == "sessions":
        payload = handler._body(optional=True)
        cid = header_cid or payload.get("client_id") or "default"
        handler._send_json(201, ai_service.create_session(str(payload.get("title") or ""), client_id=str(cid)))
        return True
    if method == "DELETE" and len(parts) == 4 and action == "sessions":
        handler._send_json(200, ai_service.delete_session(parts[3], client_id=header_cid))
        return True
    if method == "POST" and len(parts) == 4 and action == "approvals":
        payload = handler._body()
        cid = header_cid or payload.get("client_id")
        handler._send_json(
            200,
            ai_service.resolve_approval(
                parts[3],
                str(payload.get("decision") or "").strip(),
                str(payload.get("reason") or ""),
                client_id=str(cid) if cid else None,
            ),
        )
        return True
    if method == "POST" and len(parts) == 5 and action == "runs" and parts[4] == "cancel":
        payload = handler._body(optional=True)
        cid = header_cid or payload.get("client_id")
        handler._send_json(200, ai_service.cancel_run(parts[3], client_id=str(cid) if cid else None))
        return True
    if method == "POST" and len(parts) == 5 and action == "runs" and parts[4] == "steer":
        payload = handler._body()
        cid = header_cid or payload.get("client_id")
        handler._send_json(
            200,
            ai_service.steer_run(
                parts[3],
                str(payload.get("text") or ""),
                client_id=str(cid) if cid else None,
            ),
        )
        return True
    if method == "POST" and len(parts) == 3 and action == "chat":
        payload = handler._body()
        run = ai_service.start_chat_run(payload, client_id=header_cid)
        _stream_sse_run(handler, run)
        return True
    return False


def _stream_sse_run(handler, run: AgentRun) -> None:
    """以 text/event-stream (SSE) 方式实时推送 AgentRun 事件，断开连接时自动触发取消。"""
    handler.send_response(200)
    handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
    handler.send_header("Cache-Control", "no-cache, no-transform")
    handler.send_header("X-Accel-Buffering", "no")
    handler.send_header("Connection", "close")
    handler.close_connection = True
    handler.end_headers()
    try:
        while True:
            try:
                item = run.events.get(timeout=15.0)
            except queue.Empty:
                # 周期发送 SSE 心跳注释，防止长推理/等待审批期间代理断开连接
                handler.wfile.write(b": ping\n\n")
                handler.wfile.flush()
                continue
            if item is None:
                break
            event_name = item["event"]
            data_json = json.dumps(item["data"], ensure_ascii=False, allow_nan=False)
            frame = f"event: {event_name}\ndata: {data_json}\n\n".encode("utf-8")
            handler.wfile.write(frame)
            handler.wfile.flush()
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
        run.cancel_event.set()
