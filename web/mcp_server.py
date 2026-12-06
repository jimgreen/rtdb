"""RTDB 标准 MCP (Model Context Protocol) 服务端，零外部依赖实现。

支持两种标准传输模式：
1. stdio 模式（供 Claude Desktop / Cursor / VS Code / Antigravity 等本地 AI 客户端直连）：
   python -m web.mcp_server --workspace-dir D:\\codex\\workspace [--readonly]
2. Streamable HTTP 模式（已内置挂载到 web.sqlite_server 的 POST/GET/DELETE /mcp 路由）：
   http://127.0.0.1:8878/mcp

严格遵守 MCP JSON-RPC 2.0 规范（兼容 2025-03-26 与 2024-11-05 协议版本）。
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import uuid
from pathlib import Path
from typing import Any

from .errors import APIError
from .mcp_tools import RTDBMCPToolset
from .sqlite_service import browser_value

SUPPORTED_PROTOCOL_VERSIONS = ("2025-03-26", "2024-11-05")
SERVER_INFO = {
    "name": "rtdb-mcp-server",
    "version": "1.0.0",
}


class RTDBMCPServer:
    """标准 MCP JSON-RPC 2.0 协议处理器（可同时复用于 stdio 与 Streamable HTTP）。"""

    def __init__(self, workspaces, *, readonly: bool = False, tool_prefix: str = "rtdb_") -> None:
        self.toolset = RTDBMCPToolset(workspaces, readonly=readonly, tool_prefix=tool_prefix)
        self.readonly = bool(readonly)
        self._sessions: set[str] = set()
        self._sessions_lock = threading.Lock()

    def create_session_id(self) -> str:
        sid = uuid.uuid4().hex
        with self._sessions_lock:
            if len(self._sessions) >= 256:
                self._sessions.clear()
            self._sessions.add(sid)
        return sid

    def close_session(self, session_id: str | None) -> bool:
        if not session_id:
            return False
        with self._sessions_lock:
            if session_id in self._sessions:
                self._sessions.remove(session_id)
                return True
        return False

    @staticmethod
    def _error_response(req_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
        err: dict[str, Any] = {"code": code, "message": message}
        if data is not None:
            err["data"] = browser_value(data)
        return {"jsonrpc": "2.0", "id": req_id, "error": err}

    @staticmethod
    def _ok_response(req_id: Any, result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "result": browser_value(result)}

    def handle_message(self, payload: Any) -> dict[str, Any] | list[dict[str, Any]] | None:
        """处理单个或批量 JSON-RPC 2.0 消息；通知类消息返回 None。"""
        if isinstance(payload, list):
            if not payload:
                return self._error_response(None, -32600, "无效的空 JSON-RPC 批量请求")
            responses = []
            for item in payload:
                resp = self._handle_single(item)
                if resp is not None:
                    responses.append(resp)
            return responses if responses else None
        return self._handle_single(payload)

    def _handle_single(self, message: Any) -> dict[str, Any] | None:
        if not isinstance(message, dict):
            return self._error_response(None, -32600, "JSON-RPC 消息必须是对象")
        if message.get("jsonrpc") != "2.0":
            return self._error_response(message.get("id"), -32600, "仅支持 JSON-RPC 2.0")

        method = message.get("method")
        has_id = "id" in message
        req_id = message.get("id")
        params = message.get("params")
        if params is None:
            params = {}
        if not isinstance(method, str) or not method:
            return self._error_response(req_id, -32600, "缺少有效的 method")
        if not isinstance(params, dict):
            return self._error_response(req_id, -32602, "params 必须是 JSON 对象")

        # 通知类消息（无 id）无需响应
        if not has_id:
            return None

        try:
            if method == "initialize":
                requested = params.get("protocolVersion")
                protocol = requested if requested in SUPPORTED_PROTOCOL_VERSIONS else SUPPORTED_PROTOCOL_VERSIONS[0]
                return self._ok_response(req_id, {
                    "protocolVersion": protocol,
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                        "prompts": {"listChanged": False},
                    },
                    "serverInfo": SERVER_INFO,
                    "instructions": (
                        "RTDB 实时数据库 MCP 服务。建议先调用 rtdb_list_workspaces 和 rtdb_list_databases 确定目标库，"
                        "再通过 rtdb_list_tables / rtdb_get_schema 查看表结构与主键，修改数据请优先使用带乐观锁 version 的 rtdb_edit_cells。"
                    ),
                })

            if method == "ping":
                return self._ok_response(req_id, {})

            if method == "tools/list":
                return self._ok_response(req_id, {"tools": self.toolset.list_tools()})

            if method == "tools/call":
                tool_name = params.get("name")
                if not isinstance(tool_name, str) or not tool_name:
                    return self._error_response(req_id, -32602, "tools/call 缺少工具名称 name")
                arguments = params.get("arguments")
                if arguments is not None and not isinstance(arguments, dict):
                    return self._error_response(req_id, -32602, "tools/call 的 arguments 必须是对象")
                try:
                    result = self.toolset.call_tool_safe_sql_check(tool_name, arguments or {})
                except KeyError as exc:
                    return self._error_response(req_id, -32602, str(exc))
                return self._ok_response(req_id, result)

            if method == "resources/list":
                return self._ok_response(req_id, {"resources": self.toolset.list_resources()})

            if method == "resources/read":
                uri = params.get("uri")
                if not isinstance(uri, str) or not uri:
                    return self._error_response(req_id, -32602, "resources/read 缺少 uri")
                return self._ok_response(req_id, {"contents": self.toolset.read_resource(uri)})

            if method == "prompts/list":
                return self._ok_response(req_id, {"prompts": self.toolset.list_prompts()})

            if method == "prompts/get":
                prompt_name = params.get("name")
                if not isinstance(prompt_name, str) or not prompt_name:
                    return self._error_response(req_id, -32602, "prompts/get 缺少 name")
                return self._ok_response(req_id, self.toolset.get_prompt(prompt_name, params.get("arguments")))

            if method == "logging/setLevel":
                return self._ok_response(req_id, {})

            return self._error_response(req_id, -32601, f"不支持的 MCP 方法: {method}")
        except APIError as exc:
            return self._error_response(req_id, -32000 - (exc.status % 1000), exc.message, exc.details)
        except Exception as exc:
            return self._error_response(req_id, -32603, f"内部错误: {exc}")


# =============================================================================
# stdio 传输循环（兼容标准 NDJSON 换行帧 与 Content-Length 帧）
# =============================================================================

def _read_stdio_message(stream) -> tuple[Any, str] | None:
    """从二进制 stdin 读取一条 JSON-RPC 消息，返回 (payload, framing_mode)。"""
    while True:
        line = stream.readline()
        if not line:
            return None
        stripped = line.strip()
        if not stripped:
            continue
        # 兼容 LSP/MCP Content-Length 帧
        if stripped.lower().startswith(b"content-length:"):
            try:
                content_length = int(stripped.split(b":", 1)[1].strip())
            except ValueError as exc:
                raise ValueError("无效的 Content-Length 帧头") from exc
            while True:
                hdr = stream.readline()
                if not hdr or hdr in (b"\r\n", b"\n"):
                    break
            body = stream.read(content_length)
            if len(body) != content_length:
                return None
            return json.loads(body.decode("utf-8")), "lsp"
        # 标准 MCP stdio NDJSON 帧（每行一条 JSON）
        return json.loads(stripped.decode("utf-8")), "ndjson"


def _write_stdio_message(stream, payload: Any, framing: str = "ndjson") -> None:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if framing == "lsp":
        header = f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii")
        stream.write(header + raw)
    else:
        stream.write(raw + b"\n")
    stream.flush()


def serve_stdio(mcp_server: RTDBMCPServer, *, stdin=None, stdout=None) -> None:
    """在 stdio 上阻塞运行 MCP JSON-RPC 2.0 服务循环。"""
    in_stream = stdin if stdin is not None else sys.stdin.buffer
    out_stream = stdout if stdout is not None else sys.stdout.buffer
    while True:
        try:
            packet = _read_stdio_message(in_stream)
        except json.JSONDecodeError as exc:
            _write_stdio_message(out_stream, RTDBMCPServer._error_response(None, -32700, f"JSON 解析失败: {exc}"))
            continue
        except ValueError as exc:
            _write_stdio_message(out_stream, RTDBMCPServer._error_response(None, -32600, str(exc)))
            continue
        if packet is None:
            break
        payload, framing = packet
        response = mcp_server.handle_message(payload)
        if response is not None:
            _write_stdio_message(out_stream, response, framing=framing)


# =============================================================================
# Streamable HTTP (/mcp) 适配器（供 web/sqlite_server.py 直接挂载）
# =============================================================================

def handle_mcp_http_get(handler, mcp_server: RTDBMCPServer) -> None:
    """GET /mcp 或 /api/mcp：返回 MCP 端点能力说明、高危工具列表与存活状态。"""
    handler._send_json(200, {
        "ok": True,
        "protocol": "mcp-streamable-http",
        "supported_versions": list(SUPPORTED_PROTOCOL_VERSIONS),
        "server": SERVER_INFO,
        "readonly": mcp_server.readonly,
        "tool_prefix": mcp_server.toolset.tool_prefix,
        "tools_count": len(mcp_server.toolset.list_tools()),
        "high_risk_tools": mcp_server.toolset.high_risk_tools(),
        "endpoints": ["/mcp", "/api/mcp"],
    })


def handle_mcp_http_delete(handler, mcp_server: RTDBMCPServer) -> None:
    """DELETE /mcp：按 Mcp-Session-Id 优雅关闭 HTTP MCP 会话。"""
    sid = handler.headers.get("Mcp-Session-Id")
    mcp_server.close_session(sid)
    handler.send_response(204)
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()


def handle_mcp_http_post(handler, mcp_server: RTDBMCPServer) -> None:
    """POST /mcp：标准 MCP Streamable HTTP JSON-RPC 2.0 请求入口。"""
    raw_length = handler.headers.get("Content-Length")
    if handler.headers.get("Transfer-Encoding"):
        raise APIError(501, "暂不支持 Transfer-Encoding 分块请求体")
    try:
        length = int(raw_length) if raw_length is not None else 0
    except (TypeError, ValueError) as exc:
        raise APIError(400, "Content-Length 必须为非负整数") from exc
    if length <= 0 or length > 16 * 1024 * 1024:
        raise APIError(400, "MCP 请求体为空或超过 16 MiB 上限")
    raw = handler.rfile.read(length)
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        body = json.dumps(
            RTDBMCPServer._error_response(None, -32700, f"JSON 解析失败: {exc}"),
            ensure_ascii=False,
        ).encode("utf-8")
        handler.send_response(400)
        handler.send_header("Content-Type", "application/json; charset=utf-8")
        handler.send_header("Content-Length", str(len(body)))
        handler.send_header("Cache-Control", "no-store")
        handler.end_headers()
        handler.wfile.write(body)
        return

    is_init = isinstance(payload, dict) and payload.get("method") == "initialize"
    session_id = handler.headers.get("Mcp-Session-Id") or (mcp_server.create_session_id() if is_init else None)
    response = mcp_server.handle_message(payload)
    if response is None:
        handler.send_response(202)
        if session_id:
            handler.send_header("Mcp-Session-Id", session_id)
        handler.send_header("Cache-Control", "no-store")
        handler.end_headers()
        return

    body = json.dumps(browser_value(response), ensure_ascii=False, allow_nan=False).encode("utf-8")
    handler.send_response(200)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    if session_id:
        handler.send_header("Mcp-Session-Id", session_id)
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.end_headers()
    handler.wfile.write(body)


def create_standalone_mcp_server(
    *,
    root: Path | str | None = None,
    workspace_dir: Path | str | None = None,
    runtime: Path | str | None = None,
    scene: Path | str | None = None,
    strict_root: bool | None = None,
    data_dir: Path | str | None = None,
    schema_dir: Path | str | None = None,
    readonly: bool = False,
):
    """创建独立运行的 RTDB MCP Server（用于 stdio 模式或嵌入式脚本调用）。"""
    import config
    from types import SimpleNamespace
    from .management import SQLiteManagement
    from .sample_points import SampleTrendRegistry
    from .sqlite_service import SQLiteManager
    from .tasks import TaskRegistry
    from .workspace import WorkspaceCatalog
    from .write_receipts import AuditDelivery

    base = Path(root).resolve() if root else config.PROJECT_ROOT
    active_runtime = config.get_runtime(runtime)
    effective_root, active_scene = config.resolve_workspace_root(
        workspace=workspace_dir,
        runtime=runtime,
        scene=scene,
        root=base,
    )
    use_strict = (
        bool(strict_root)
        if strict_root is not None
        else (workspace_dir is not None or runtime is not None or scene is not None)
    )
    catalog = WorkspaceCatalog(
        effective_root,
        strict_root=use_strict,
        runtime=active_runtime,
        scene=active_scene,
    )
    if catalog.strict_root:
        data_dir, schema_dir = catalog.storage_paths(data_dir, schema_dir)
    manager = SQLiteManager(
        data_dir or base / "sqlite_dat",
        schema_dir or base / "def" / "table",
        strict_paths=catalog.strict_root,
    )
    default_ctx = SimpleNamespace(
        sqlite_manager=manager,
        management=SQLiteManagement(manager),
        tasks=None,
        audit_delivery=None,
        sample_trends=None,
    )
    try:
        default_ctx.tasks = TaskRegistry(manager.data_dir / ".web-tasks", manager)
        default_ctx.audit_delivery = manager.audit_delivery = AuditDelivery(manager)
        default_ctx.sample_trends = SampleTrendRegistry(manager.data_dir)
    except BaseException:
        if default_ctx.sample_trends is not None:
            default_ctx.sample_trends.close()
        if default_ctx.audit_delivery is not None:
            default_ctx.audit_delivery.close()
        if default_ctx.tasks is not None:
            default_ctx.tasks.close()
        manager.close()
        raise
    catalog.default = default_ctx

    mcp = RTDBMCPServer(catalog, readonly=readonly)

    def close_all() -> None:
        if default_ctx.sample_trends is not None:
            default_ctx.sample_trends.close()
        catalog.close()
        if default_ctx.tasks is not None:
            default_ctx.tasks.close()
        if default_ctx.audit_delivery is not None:
            default_ctx.audit_delivery.close()
        manager.close()

    return mcp, close_all


def main(argv: list[str] | None = None) -> int:
    import config

    parser = argparse.ArgumentParser(description="RTDB MCP (Model Context Protocol) stdio 服务端")
    parser.add_argument("--root", type=Path, default=config.PROJECT_ROOT, help="RTDB 仓库根目录")
    config.add_workspace_scene_args(parser)
    parser.add_argument("--data-dir", type=Path, help="默认数据目录（位于工作区内）")
    parser.add_argument("--schema-dir", type=Path, help="默认结构定义导出目录（位于工作区内）")
    parser.add_argument("--readonly", action="store_true", help="开启严格只读模式，禁止所有写操作工具")
    args = parser.parse_args(argv)

    mcp, close_all = create_standalone_mcp_server(
        root=args.root,
        workspace_dir=args.workspace_dir,
        runtime=args.runtime,
        scene=args.scene,
        strict_root=True,
        data_dir=args.data_dir,
        schema_dir=args.schema_dir,
        readonly=args.readonly,
    )
    runtime_val = getattr(mcp.toolset.workspaces, "runtime", "")
    scene_val = getattr(mcp.toolset.workspaces, "scene", "")
    runtime_hint = f", runtime={runtime_val}" if runtime_val else ""
    scene_hint = f", scene={scene_val}" if scene_val else ""
    sys.stderr.write(
        f"[rtdb-mcp] stdio server ready (workspace={mcp.toolset.workspaces.root}{runtime_hint}{scene_hint}, readonly={args.readonly})\n"
    )
    sys.stderr.flush()
    try:
        serve_stdio(mcp)
    except KeyboardInterrupt:
        pass
    finally:
        close_all()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
