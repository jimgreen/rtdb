"""RTDB MCP 工具、资源与提示词定义层。

直接复用 WorkspaceCatalog / SQLiteManager / SQLiteManagement / SampleTrendRegistry，
与 Web 管理终端共享同一套工作区沙箱、乐观锁并发校验、单事务回执与持久化审计日志。
"""
from __future__ import annotations

import json
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable

from core import SchemaError
from core.sqlite_db import SQLiteBusyError
from .audit import status_for_exception
from .errors import APIError
from .management import SQLiteManagement
from .runtime_log import DEFAULT_RETENTION_DAYS, MAX_RETENTION_DAYS, MIN_RETENTION_DAYS
from .schema_operations import preview as preview_schema_change, query_plan
from .sqlite_service import browser_value, fingerprint

# 对 AI 上下文做合理截断保护，避免超大单次导出撑爆模型窗口
DEFAULT_EXPORT_MAX_CHARS = 120_000


def _json_dumps(data: Any) -> str:
    return json.dumps(browser_value(data), ensure_ascii=False, indent=2, allow_nan=False)


def _norm_ws(workspace: Any) -> str:
    if workspace is None:
        return ""
    text = str(workspace).strip()
    return "" if text in ("", ".") else text


def _require_str(args: dict[str, Any], key: str, label: str | None = None) -> str:
    value = args.get(key)
    if not isinstance(value, str) or not value.strip():
        raise APIError(400, f"缺少必填字符串参数 {label or key}")
    return value.strip()


def _optional_str(args: dict[str, Any], key: str, default: str = "") -> str:
    value = args.get(key)
    if value is None:
        return default
    if not isinstance(value, str):
        raise APIError(400, f"参数 {key} 必须是字符串")
    return value.strip()


def _optional_int(
    args: dict[str, Any],
    key: str,
    default: int,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    raw = args.get(key)
    if raw is None:
        val = default
    elif isinstance(raw, bool) or not isinstance(raw, int):
        raise APIError(400, f"参数 {key} 必须是整数")
    else:
        val = raw
    if minimum is not None and val < minimum:
        raise APIError(400, f"参数 {key} 不能小于 {minimum}")
    if maximum is not None and val > maximum:
        raise APIError(400, f"参数 {key} 不能大于 {maximum}")
    return val


def _tool_spec(
    name: str,
    description: str,
    properties: dict[str, Any],
    *,
    required: list[str] | None = None,
    read_only: bool = True,
    destructive: bool = False,
    high_risk: bool = False,
    idempotent: bool = False,
    handler: Callable[["RTDBMCPToolset", dict[str, Any]], Any],
) -> dict[str, Any]:
    is_high = bool(destructive or high_risk)
    if read_only:
        risk_level = "read"
        tag = "【只读】"
    elif is_high:
        risk_level = "high_risk"
        tag = "【高危写操作】"
    else:
        risk_level = "write"
        tag = "【写操作】"
    labeled_desc = description if description.startswith("【") else f"{tag}{description}"
    return {
        "name": name,
        "description": labeled_desc,
        "inputSchema": {
            "type": "object",
            "properties": properties,
            "required": required or [],
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": read_only,
            "destructiveHint": destructive,
            "idempotentHint": idempotent,
            "openWorldHint": False,
            "riskLevel": risk_level,
            "requiresConfirmation": is_high,
        },
        "_read_only": read_only,
        "_risk_level": risk_level,
        "_handler": handler,
    }


_WS_PROP = {
    "type": "string",
    "description": "工作区相对目录路径（如 'realtime/qinling/sqldb/agc'），留空或 '.' 表示根目录。",
}
_DB_PROP = {
    "type": "string",
    "description": "数据库文件名（如 'agc.db'）。可通过 rtdb_list_databases 获取。",
}
_TABLE_PROP = {
    "type": "string",
    "description": "数据表英文名（如 'agc_control_settings'）。可通过 rtdb_list_tables 获取。",
}


class RTDBMCPToolset:
    """将 RTDB 完整能力封装为面向 AI 的 MCP Tools / Resources / Prompts。"""

    def __init__(self, workspaces, *, readonly: bool = False, tool_prefix: str = "rtdb_") -> None:
        self.workspaces = workspaces
        self.readonly = bool(readonly)
        self.tool_prefix = str(tool_prefix or "")
        self._tools: dict[str, dict[str, Any]] = {}
        self._register_all_tools()

    def _prefixed(self, base_name: str) -> str:
        """按模块前缀统一规范工具名（若已带当前前缀则不重复拼接）。"""
        if not self.tool_prefix:
            return base_name
        if base_name.startswith(self.tool_prefix):
            return base_name
        if base_name.startswith("rtdb_"):
            return self.tool_prefix + base_name.removeprefix("rtdb_")
        return self.tool_prefix + base_name

    def high_risk_tools(self) -> list[str]:
        return [name for name, spec in self._tools.items() if spec.get("_risk_level") == "high_risk"]

    @contextmanager
    def _use_context(self, workspace: str = "", database: str | None = None):
        """安全获取并释放工作区上下文与目标数据库管理器。"""
        ws = _norm_ws(workspace)
        ctx = self.workspaces.acquire(ws) if hasattr(self.workspaces, "acquire") else self.workspaces.get(ws)
        try:
            manager = ctx.sqlite_manager
            if database:
                manager = manager.for_database(database)
            mgmt = SQLiteManagement(manager)
            yield ctx, manager, mgmt
        finally:
            if hasattr(self.workspaces, "release"):
                self.workspaces.release(ctx)

    def _audit(
        self,
        manager,
        *,
        category: str,
        operation: str,
        status: str,
        table: str | None,
        duration_ms: float,
        tool_name: str,
        result: Any = None,
        error: Exception | None = None,
    ) -> None:
        try:
            manager.record_operation(
                category=category,
                operation=f"[MCP] {operation}",
                status=status,
                http_status=200 if status == "success" else status_for_exception(error or APIError(500, "error")),
                method="MCP",
                path=f"/mcp/tools/{tool_name}",
                table=table,
                duration_ms=duration_ms,
                result=result if status == "success" else None,
                error=error,
            )
        except Exception:
            # 审计失败不应覆盖主业务逻辑结果
            pass

    def _sanitize_metadata(self, payload: Any) -> Any:
        if getattr(self.workspaces, "strict_root", False):
            from .sqlite_server import _relative_metadata
            return _relative_metadata(payload, self.workspaces.root)
        return payload

    def list_tools(self) -> list[dict[str, Any]]:
        result = []
        for spec in self._tools.values():
            result.append({
                "name": spec["name"],
                "description": spec["description"],
                "inputSchema": spec["inputSchema"],
                "annotations": spec["annotations"],
            })
        return result

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        spec = self._tools.get(name)
        if spec is None:
            raise KeyError(f"未知的 MCP 工具: {name}")
        args = arguments if isinstance(arguments, dict) else {}
        if self.readonly and not spec["_read_only"]:
            return {
                "isError": True,
                "content": [{
                    "type": "text",
                    "text": _json_dumps({
                        "error": f"当前 RTDB MCP 服务处于只读模式 (--readonly)，已拒绝写操作工具 {name}",
                        "readonly": True,
                    }),
                }],
            }
        try:
            data = spec["_handler"](self, args)
            data = self._sanitize_metadata(data)
            return {
                "isError": False,
                "content": [{"type": "text", "text": _json_dumps(data)}],
                "structuredContent": browser_value(data) if isinstance(data, dict) else {"result": browser_value(data)},
            }
        except (APIError, SchemaError, SQLiteBusyError, ValueError, TypeError, OverflowError) as exc:
            detail: dict[str, Any] = {"error": getattr(exc, "message", str(exc))}
            if isinstance(exc, APIError):
                detail["status"] = exc.status
                if exc.details is not None:
                    detail["details"] = exc.details
            detail = self._sanitize_metadata(detail)
            return {
                "isError": True,
                "content": [{"type": "text", "text": _json_dumps(detail)}],
            }

    # =========================================================================
    # MCP Resources & Prompts
    # =========================================================================

    def list_resources(self) -> list[dict[str, Any]]:
        return [
            {
                "uri": "rtdb://workspaces",
                "name": "RTDB 工作区与数据库清单",
                "description": "列出当前工作区根目录及含数据库文件的全部子目录概览。",
                "mimeType": "application/json",
            },
            {
                "uri": "rtdb://manual",
                "name": "RTDB 操作与结构定义速查",
                "description": "面向 AI 的 RTDB 表定义格式、SQL 安全规则、乐观锁版本编辑规范速查。",
                "mimeType": "text/markdown",
            },
        ]

    def read_resource(self, uri: str) -> list[dict[str, Any]]:
        if uri == "rtdb://workspaces":
            payload = self._sanitize_metadata(self.workspaces.listing())
            return [{
                "uri": uri,
                "mimeType": "application/json",
                "text": _json_dumps(payload),
            }]
        if uri == "rtdb://manual":
            text = (
                "# RTDB AI 调用速查\n\n"
                "## 1. 标准操作顺序\n"
                "1. 调用 `rtdb_list_workspaces` 找到含 `.db` 的工作区相对路径 `workspace`。\n"
                "2. 调用 `rtdb_list_databases` 确认目标数据库文件名 `database`。\n"
                "3. 调用 `rtdb_list_tables` 与 `rtdb_get_schema` 了解表的中英文名、主键、字段类型与 `schema_version`。\n"
                "4. 读取记录优先用 `rtdb_query_rows`（自带每行 `ref.key` 与 `ref.version`）或 `rtdb_execute_sql`。\n"
                "5. 修改记录使用 `rtdb_edit_cells`（携带 `key` 和 `version` 防并发覆盖）；删除记录用 `rtdb_delete_rows`。\n"
                "6. 改表结构或索引前务必先调用 `rtdb_preview_schema_change`，确认无误再调用 `rtdb_update_schema`。\n\n"
                "## 2. 表定义结构（TableDefinition）\n"
                "```json\n"
                "{\n"
                "  \"head\": {\"chn_name\": \"设备表\", \"eng_name\": \"devices\"},\n"
                "  \"columns\": [\n"
                "    {\"chn_name\": \"编号\", \"eng_name\": \"id\", \"primary_key\": true, \"data_type\": \"int\", \"disp_type\": \"整数\", \"disp_menu\": \"\"},\n"
                "    {\"chn_name\": \"名称\", \"eng_name\": \"name\", \"primary_key\": false, \"data_type\": \"str\", \"disp_type\": \"文本\", \"disp_menu\": \"\"}\n"
                "  ],\n"
                "  \"indexes\": [[\"name\"]]\n"
                "}\n"
                "```\n\n"
                "## 3. 安全约束\n"
                "- SQL 查询单次最多返回 500 行、超时 5 秒；禁止 DDL、PRAGMA、ATTACH 与多语句。\n"
                "- SQL 写入（INSERT/UPDATE/DELETE）必须显式传 `confirm=表名`；清表与删空表同样强制确认表名。\n"
                "- 64 位大整数主键以十进制字符串返回，编辑回传时请原样保持。\n"
            )
            return [{
                "uri": uri,
                "mimeType": "text/markdown",
                "text": text,
            }]
        raise APIError(404, f"未知的资源 URI: {uri}")

    def list_prompts(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "rtdb_inspect_database",
                "description": "指导 AI 对指定工作区数据库做一次完整的结构、抽样数据、完整性与审计日志体检。",
                "arguments": [
                    {"name": "workspace", "description": "工作区相对路径，默认根目录 '.'", "required": False},
                    {"name": "database", "description": "目标数据库文件名（如 agc.db）", "required": True},
                ],
            },
            {
                "name": "rtdb_safe_edit_workflow",
                "description": "指导 AI 遵循乐观锁与预览校验原则，安全完成记录修改或表结构迁移。",
                "arguments": [
                    {"name": "workspace", "description": "工作区相对路径", "required": False},
                    {"name": "database", "description": "数据库文件名", "required": True},
                    {"name": "table", "description": "数据表英文名", "required": True},
                    {"name": "goal", "description": "要执行的修改目标说明", "required": True},
                ],
            },
        ]

    def get_prompt(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        args = arguments if isinstance(arguments, dict) else {}
        if name == "rtdb_inspect_database":
            ws = _norm_ws(args.get("workspace")) or "."
            db = str(args.get("database") or "").strip() or "<database.db>"
            return {
                "description": "RTDB 数据库全面体检提示词",
                "messages": [{
                    "role": "user",
                    "content": {
                        "type": "text",
                        "text": (
                            f"请对 RTDB 工作区 `{ws}` 中的数据库 `{db}` 进行一次只读全面体检：\n"
                            f"1. 调用 `rtdb_list_tables` 获取所有表、行数与异常状态；\n"
                            f"2. 对核心非空表调用 `rtdb_get_schema` 和 `rtdb_check_table` 核对结构与完整性；\n"
                            f"3. 用 `rtdb_query_rows`（limit=5）抽样查看关键表数据；\n"
                            f"4. 调用 `rtdb_query_logs`（status='failure', page_size=20）检查近期报错日志；\n"
                            f"5. 最后给出简明的体检结论与风险建议。"
                        ),
                    },
                }],
            }
        if name == "rtdb_safe_edit_workflow":
            ws = _norm_ws(args.get("workspace")) or "."
            db = str(args.get("database") or "").strip() or "<database.db>"
            tbl = str(args.get("table") or "").strip() or "<table>"
            goal = str(args.get("goal") or "").strip() or "修改目标记录"
            return {
                "description": "RTDB 安全改数与结构迁移提示词",
                "messages": [{
                    "role": "user",
                    "content": {
                        "type": "text",
                        "text": (
                            f"请在 RTDB 工作区 `{ws}` / 数据库 `{db}` / 表 `{tbl}` 上安全完成：{goal}\n"
                            f"请严格遵守以下安全步骤：\n"
                            f"1. 先调用 `rtdb_get_schema` 确认主键、数据类型与枚举选项；\n"
                            f"2. 调用 `rtdb_query_rows` 查出目标记录当前的 `ref.key` 与 `ref.version`；\n"
                            f"3. 若涉及改结构/索引，先调用 `rtdb_preview_schema_change` 核验通过后再调用 `rtdb_update_schema`；\n"
                            f"4. 若修改记录，使用 `rtdb_edit_cells` 并携带每条记录的 `key` 与 `version`；\n"
                            f"5. 提交后重新查询核实结果并汇报变更摘要。"
                        ),
                    },
                }],
            }
        raise APIError(404, f"未知的 Prompt: {name}")

    # =========================================================================
    # 29 个 RTDB 核心工具实现
    # =========================================================================

    def _register(self, spec: dict[str, Any]) -> None:
        full_name = self._prefixed(spec["name"])
        spec["name"] = full_name
        self._tools[full_name] = spec

    def _register_all_tools(self) -> None:
        # ---- 1. 工作区与数据库管理 ----
        self._register(_tool_spec(
            "rtdb_list_workspaces",
            "列出 RTDB 工作区根目录及全部子目录与数据库数量（可选仅返回含数据库的目录）。",
            {
                "only_with_databases": {"type": "boolean", "description": "设为 true 时仅返回包含至少 1 个数据库文件的目录。"},
            },
            read_only=True,
            idempotent=True,
            handler=self._t_list_workspaces,
        ))
        self._register(_tool_spec(
            "rtdb_list_databases",
            "列出指定工作区目录下的所有 .db 数据库文件、中文名、表数、体积及健康状态。",
            {
                "workspace": _WS_PROP,
                "include_file_details": {"type": "boolean", "description": "是否返回更完整的文件体积与校验详情（默认 false）。"},
            },
            read_only=True,
            idempotent=True,
            handler=self._t_list_databases,
        ))
        self._register(_tool_spec(
            "rtdb_create_directory",
            "在指定工作区目录下创建一个新的子目录（受工作区沙箱保护）。",
            {
                "workspace": _WS_PROP,
                "name": {"type": "string", "description": "要创建的新目录名（单级目录名，不能包含路径分隔符）。"},
            },
            required=["name"],
            read_only=False,
            handler=self._t_create_directory,
        ))
        self._register(_tool_spec(
            "rtdb_create_database",
            "在指定工作区新建一个 SQLite 数据库文件（可创建空库，也可同时创建首张表或多张表）。",
            {
                "workspace": _WS_PROP,
                "name": {"type": "string", "description": "数据库英文文件名（可省略 .db 后缀，如 'demo_ems'）。"},
                "chn_name": {"type": "string", "description": "数据库中文名称（可选）。"},
                "first_table": {"type": "string", "description": "可选首张表英文名；留空则创建空数据库。"},
                "tables": {"type": "array", "description": "可选多表定义列表，每项为包含 head 与 columns 的 TableDefinition。", "items": {"type": "object"}},
            },
            required=["name"],
            read_only=False,
            handler=self._t_create_database,
        ))
        self._register(_tool_spec(
            "rtdb_service_info",
            "获取 RTDB 服务状态、SQLite 版本、WAL/FULL 持久化策略、分页上限与当前目录信息。",
            {
                "workspace": _WS_PROP,
                "database": _DB_PROP,
            },
            read_only=True,
            idempotent=True,
            handler=self._t_service_info,
        ))

        # ---- 2. 表结构与索引管理 ----
        self._register(_tool_spec(
            "rtdb_list_tables",
            "列出指定数据库的全部逻辑表（英文名、中文名、记录数、主键与结构状态）。",
            {
                "workspace": _WS_PROP,
                "database": _DB_PROP,
                "keyword": {"type": "string", "description": "按英文或中文表名包含过滤（可选）。"},
                "nonempty_only": {"type": "boolean", "description": "设为 true 时仅返回有记录的非空表。"},
                "include_row_counts": {"type": "boolean", "description": "是否统计各表行数（默认 true；大库自动走 O(1) 快速估算；设为 false 可极致加速仅返回结构摘要）。"},
            },
            required=["database"],
            read_only=True,
            idempotent=True,
            handler=self._t_list_tables,
        ))
        self._register(_tool_spec(
            "rtdb_get_schema",
            "读取指定表的完整结构定义（head、columns、indexes、row_count 与 schema_version）。",
            {
                "workspace": _WS_PROP,
                "database": _DB_PROP,
                "table": _TABLE_PROP,
            },
            required=["database", "table"],
            read_only=True,
            idempotent=True,
            handler=self._t_get_schema,
        ))
        self._register(_tool_spec(
            "rtdb_create_table",
            "在指定数据库中创建一张新表（传入完整 head、columns 及可选 indexes）。",
            {
                "workspace": _WS_PROP,
                "database": _DB_PROP,
                "definition": {
                    "type": "object",
                    "description": "表定义对象：{head: {eng_name, chn_name}, columns: [...], indexes?: [[...]]}。",
                },
            },
            required=["database", "definition"],
            read_only=False,
            handler=self._t_create_table,
        ))
        self._register(_tool_spec(
            "rtdb_preview_schema_change",
            "预览对已有表的结构或辅助索引变更（执行完整历史数据迁移校验，但不写入数据库）。",
            {
                "workspace": _WS_PROP,
                "database": _DB_PROP,
                "table": _TABLE_PROP,
                "definition": {"type": "object", "description": "修改后的目标表定义对象。"},
                "version": {"type": "string", "description": "当前表结构版本 schema_version（由 rtdb_get_schema 返回）。"},
            },
            required=["database", "table", "definition", "version"],
            read_only=True,
            idempotent=True,
            handler=self._t_preview_schema_change,
        ))
        self._register(_tool_spec(
            "rtdb_update_schema",
            "在单个 SQLite 事务内安全提交表结构迁移或辅助索引变更（需提供 schema_version 乐观锁）。",
            {
                "workspace": _WS_PROP,
                "database": _DB_PROP,
                "table": _TABLE_PROP,
                "definition": {"type": "object", "description": "目标表定义对象（含 head、columns、可选 indexes）。"},
                "version": {"type": "string", "description": "当前表结构版本 schema_version。"},
            },
            required=["database", "table", "definition", "version"],
            read_only=False,
            high_risk=True,
            handler=self._t_update_schema,
        ))
        self._register(_tool_spec(
            "rtdb_delete_empty_table",
            "删除指定空表的结构定义（仅允许删除 0 行空表，操作前归档至 .web-archive）。",
            {
                "workspace": _WS_PROP,
                "database": _DB_PROP,
                "table": _TABLE_PROP,
                "confirm": {"type": "string", "description": "二次确认，必须与 table 英文名完全一致。"},
                "version": {"type": "string", "description": "当前表结构版本 schema_version。"},
            },
            required=["database", "table", "confirm", "version"],
            read_only=False,
            destructive=True,
            handler=self._t_delete_empty_table,
        ))

        # ---- 3. 数据查询、SQL 与导出 ----
        self._register(_tool_spec(
            "rtdb_query_rows",
            "分页查询指定表的记录，返回每行的完整数据以及用于安全编辑/删除的 ref.key 与 ref.version。",
            {
                "workspace": _WS_PROP,
                "database": _DB_PROP,
                "table": _TABLE_PROP,
                "where": {"type": "string", "description": "可选 SQL WHERE 过滤条件（不含 WHERE 关键字，如 \"status = '运行' AND active_kw >= 1000\"）。"},
                "order": {"type": "string", "description": "可选排序子句（如 'id DESC' 或 'active_kw DESC'）。"},
                "limit": {"type": "integer", "description": "每页返回条数（1–500，默认 50）。", "minimum": 1, "maximum": 500},
                "offset": {"type": "integer", "description": "分页偏移量（默认 0）。", "minimum": 0},
            },
            required=["database", "table"],
            read_only=True,
            idempotent=True,
            handler=self._t_query_rows,
        ))
        self._register(_tool_spec(
            "rtdb_execute_sql",
            "执行受安全保护的 SQL：支持 SELECT/WITH 查询（最多 500 行），或传 confirm=表名 执行单条 INSERT/UPDATE/DELETE（只读模式拒绝写入）。",
            {
                "workspace": _WS_PROP,
                "database": _DB_PROP,
                "table": _TABLE_PROP,
                "sql": {"type": "string", "description": "单条 SQL 语句（SELECT/WITH 或受控 INSERT/UPDATE/DELETE）。"},
                "limit": {"type": "integer", "description": "查询返回行数上限（1–500，默认 100）。", "minimum": 1, "maximum": 500},
                "offset": {"type": "integer", "description": "查询偏移量（默认 0）。", "minimum": 0},
                "confirm": {"type": "string", "description": "执行 INSERT/UPDATE/DELETE 时必须传入与 table 一致的确认表名；只读查询无需提供。"},
            },
            required=["database", "table", "sql"],
            read_only=False,  # 运行时对 SELECT/WITH 额外放行，哪怕处于 --readonly 模式也可查
            high_risk=True,
            handler=self._t_execute_sql,
        ))
        # 对 rtdb_execute_sql 特殊放宽：在 call_tool 中如果处于 readonly 模式且是纯 SELECT/WITH，也允许执行
        self._register(_tool_spec(
            "rtdb_explain_sql",
            "分析指定 SELECT/WITH 语句的 SQLite 执行计划（EXPLAIN QUERY PLAN）及物理列到业务字段映射。",
            {
                "workspace": _WS_PROP,
                "database": _DB_PROP,
                "table": _TABLE_PROP,
                "sql": {"type": "string", "description": "待分析的 SELECT 或 WITH 查询语句。"},
            },
            required=["database", "table", "sql"],
            read_only=True,
            idempotent=True,
            handler=self._t_explain_sql,
        ))
        self._register(_tool_spec(
            "rtdb_export_data",
            "导出指定表或 SQL 查询的结果为 CSV 或 JSON 文本（带字符上限保护避免撑爆上下文）。",
            {
                "workspace": _WS_PROP,
                "database": _DB_PROP,
                "table": _TABLE_PROP,
                "format": {"type": "string", "enum": ["csv", "json"], "description": "导出格式：csv 或 json（默认 json）。"},
                "sql": {"type": "string", "description": "可选自定义 SELECT/WITH 查询语句；留空导出整表。"},
                "columns": {"type": "array", "items": {"type": "string"}, "description": "可选导出字段英文名列表（CSV 生效）。"},
                "max_chars": {"type": "integer", "description": "返回文本最大字符数截断上限（默认 120000）。", "minimum": 1000, "maximum": 1000000},
            },
            required=["database", "table"],
            read_only=True,
            idempotent=True,
            handler=self._t_export_data,
        ))

        # ---- 4. 数据增删改与导入 ----
        self._register(_tool_spec(
            "rtdb_insert_rows",
            "原子批量追加一条或多条记录到指定表（单事务提交，任一条校验失败则整批回滚）。",
            {
                "workspace": _WS_PROP,
                "database": _DB_PROP,
                "table": _TABLE_PROP,
                "rows": {"type": "array", "items": {"type": "object"}, "description": "待插入的记录对象数组，每条记录键为字段英文名。"},
            },
            required=["database", "table", "rows"],
            read_only=False,
            handler=self._t_insert_rows,
        ))
        self._register(_tool_spec(
            "rtdb_edit_cells",
            "单事务批量修改指定记录的单元格字段和/或追加新行（支持 key/version/stable_version、字段级原值 base_values 与 force 覆盖，避免高频刷新表陷入 409 死循环）。",
            {
                "workspace": _WS_PROP,
                "database": _DB_PROP,
                "table": _TABLE_PROP,
                "edits": {
                    "type": "array",
                    "description": "待修改项数组，每项形如 {key: [...], version: '...', stable_version?: '...', values: {field: new_val}, base_values?: {field: old_val}, force?: false}（也兼容 ref 嵌套写法）。",
                    "items": {"type": "object"},
                },
                "creates": {
                    "type": "array",
                    "description": "可选随同提交的新增记录数组。",
                    "items": {"type": "object"},
                },
                "force": {
                    "type": "boolean",
                    "description": "可选：设为 true 时整批跳过乐观锁版本冲突校验（用于高频实时刷新表强制保存）。",
                },
            },
            required=["database", "table"],
            read_only=False,
            handler=self._t_edit_cells,
        ))
        self._register(_tool_spec(
            "rtdb_delete_rows",
            "按主键与行版本精准批量删除指定记录（单事务，存在版本冲突整批回滚；可选 force 跳过版本校验）。",
            {
                "workspace": _WS_PROP,
                "database": _DB_PROP,
                "table": _TABLE_PROP,
                "records": {
                    "type": "array",
                    "description": "待删除记录引用数组，每项形如 {key: [...], version: '...', force?: false}（由 rtdb_query_rows 获取）。",
                    "items": {"type": "object"},
                },
                "force": {
                    "type": "boolean",
                    "description": "可选：设为 true 时整批跳过版本冲突校验。",
                },
            },
            required=["database", "table", "records"],
            read_only=False,
            destructive=True,
            handler=self._t_delete_rows,
        ))
        self._register(_tool_spec(
            "rtdb_clear_table",
            "清空指定表的全部数据（高危操作，强制要求 confirm=表名 且可提供 expected_count 核对当前行数）。",
            {
                "workspace": _WS_PROP,
                "database": _DB_PROP,
                "table": _TABLE_PROP,
                "confirm": {"type": "string", "description": "二次确认，必须与 table 英文名完全一致。"},
                "expected_count": {"type": "integer", "description": "可选预期当前行数，不符时拒绝清空防误删。", "minimum": 0},
            },
            required=["database", "table", "confirm"],
            read_only=False,
            destructive=True,
            handler=self._t_clear_table,
        ))
        self._register(_tool_spec(
            "rtdb_import_data",
            "以 CSV 或 JSON 文本原子导入数据到指定表（单事务提交，失败整体回滚）。",
            {
                "workspace": _WS_PROP,
                "database": _DB_PROP,
                "table": _TABLE_PROP,
                "format": {"type": "string", "enum": ["csv", "json"], "description": "输入文本格式：csv 或 json。"},
                "text": {"type": "string", "description": "CSV 或 JSON 文本内容。"},
            },
            required=["database", "table", "format", "text"],
            read_only=False,
            handler=self._t_import_data,
        ))

        # ---- 5. 完整性校验与采样点趋势 ----
        self._register(_tool_spec(
            "rtdb_check_table",
            "执行表完整性检查（SQLite quick_check、实际行数与元数据计数核对）。",
            {
                "workspace": _WS_PROP,
                "database": _DB_PROP,
                "table": _TABLE_PROP,
            },
            required=["database", "table"],
            read_only=True,
            idempotent=True,
            handler=self._t_check_table,
        ))
        self._register(_tool_spec(
            "rtdb_get_sample_trends",
            "读取指定数据库的实时采样点定义、版本及趋势采样数据（可传 since_ms 增量拉取）。",
            {
                "workspace": _WS_PROP,
                "database": _DB_PROP,
                "since_ms": {"type": "integer", "description": "可选增量起始时间戳（毫秒，默认 0 返回窗口内数据）。", "minimum": 0},
            },
            required=["database"],
            read_only=True,
            idempotent=True,
            handler=self._t_get_sample_trends,
        ))
        self._register(_tool_spec(
            "rtdb_configure_sample_trends",
            "更新指定数据库的实时采样点定义与视图设置（支持版本校验防并发覆盖）。",
            {
                "workspace": _WS_PROP,
                "database": _DB_PROP,
                "series": {"type": "array", "items": {"type": "object"}, "description": "采样点定义数组。"},
                "settings": {"type": "object", "description": "可选曲线板视图与纵轴配置。"},
                "version": {"type": "integer", "description": "可选当前配置版本号。"},
            },
            required=["database", "series"],
            read_only=False,
            handler=self._t_configure_sample_trends,
        ))

        # ---- 6. 运维诊断与审计日志 ----
        self._register(_tool_spec(
            "rtdb_query_logs",
            "分页检索持久化按日操作审计日志，支持按日期、关键词、类别、状态和表名过滤。",
            {
                "workspace": _WS_PROP,
                "database": _DB_PROP,
                "date": {"type": "string", "description": "可选日期 YYYY-MM-DD，留空查全部日期。"},
                "keyword": {"type": "string", "description": "可选关键词子串过滤。"},
                "category": {"type": "string", "enum": ["", "structure", "data", "system"], "description": "可选操作类别。"},
                "status": {"type": "string", "enum": ["", "success", "failure"], "description": "可选执行结果状态。"},
                "table": {"type": "string", "description": "可选按表名过滤。"},
                "page": {"type": "integer", "description": "页码（默认 1）。", "minimum": 1},
                "page_size": {"type": "integer", "description": "每页条数（1–200，默认 30）。", "minimum": 1, "maximum": 200},
            },
            read_only=True,
            idempotent=True,
            handler=self._t_query_logs,
        ))
        self._register(_tool_spec(
            "rtdb_ops_overview",
            "一键获取工作区运维诊断全景：全部数据库文件健康状态、存储占用与留存策略、审计投递状态及最近后台任务。",
            {
                "workspace": _WS_PROP,
            },
            read_only=True,
            idempotent=True,
            handler=self._t_ops_overview,
        ))

        # ---- 7. 按天滚动运行日志文件管理（复用 web/runtime_log.py） ----
        self._register(_tool_spec(
            "rtdb_list_runtime_log_files",
            "列出 RTDB 按天滚动运行日志文件清单（支持按日期与文件名关键字过滤，返回可用日期、文件数与占用字节数）。",
            {
                "workspace": _WS_PROP,
                "date": {"type": "string", "description": "可选自然日过滤（YYYY-MM-DD）。"},
                "filename": {"type": "string", "description": "可选日志文件名关键字过滤。"},
            },
            read_only=True,
            idempotent=True,
            handler=self._t_list_runtime_log_files,
        ))
        self._register(_tool_spec(
            "rtdb_query_runtime_logs",
            "按日期、文件名、关键字、级别（INFO/WARNING/ERROR）与条数上限查询 RTDB 按天运行日志内容。",
            {
                "workspace": _WS_PROP,
                "date": {"type": "string", "description": "可选自然日过滤（YYYY-MM-DD）。"},
                "filename": {"type": "string", "description": "可选指定日志文件名（如 rtdb-runtime-20261207.log）或名称关键字。"},
                "keyword": {"type": "string", "description": "可选正文关键词过滤（不区分大小写）。"},
                "level": {"type": "string", "enum": ["", "DEBUG", "INFO", "WARNING", "ERROR"], "description": "可选日志级别过滤。"},
                "log_type": {"type": "string", "description": "可选日志分类过滤（如 system / write / task）。"},
                "limit": {"type": "integer", "description": "最多返回行数（1–2000，默认 200）。", "minimum": 1, "maximum": 2000},
                "order": {"type": "string", "enum": ["desc", "asc"], "description": "返回顺序：desc（最新优先，默认）或 asc。"},
            },
            read_only=True,
            idempotent=True,
            handler=self._t_query_runtime_logs,
        ))
        self._register(_tool_spec(
            "rtdb_get_runtime_log_policy",
            "获取 RTDB 运行日志保留策略与磁盘占用摘要（保留天数、日志目录、文件数与总字节数）。",
            {
                "workspace": _WS_PROP,
            },
            read_only=True,
            idempotent=True,
            handler=self._t_get_runtime_log_policy,
        ))
        self._register(_tool_spec(
            "rtdb_set_runtime_log_retention",
            "设置 RTDB 运行日志保留天数（1–3650 天，默认 90）并立即清理过期日志文件。",
            {
                "workspace": _WS_PROP,
                "retention_days": {
                    "type": "integer",
                    "description": "保留天数（1–3650 整数，默认 90）。",
                    "minimum": MIN_RETENTION_DAYS,
                    "maximum": MAX_RETENTION_DAYS,
                },
            },
            read_only=False,
            handler=self._t_set_runtime_log_retention,
        ))

    def call_tool_safe_sql_check(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """兼容 --readonly 模式下放行 rtdb_execute_sql 的纯 SELECT/WITH 查询。"""
        if self.readonly and name == self._prefixed("rtdb_execute_sql"):
            args = arguments if isinstance(arguments, dict) else {}
            sql_text = str(args.get("sql") or "").lstrip()
            first = sql_text.split(None, 1)[0].upper() if sql_text else ""
            if first in ("SELECT", "WITH"):
                try:
                    data = self._t_execute_sql(self, {**args, "_force_readonly": True})
                    data = self._sanitize_metadata(data)
                    return {
                        "isError": False,
                        "content": [{"type": "text", "text": _json_dumps(data)}],
                        "structuredContent": browser_value(data) if isinstance(data, dict) else {"result": browser_value(data)},
                    }
                except (APIError, SchemaError, SQLiteBusyError, ValueError, TypeError, OverflowError) as exc:
                    detail: dict[str, Any] = {"error": getattr(exc, "message", str(exc))}
                    if isinstance(exc, APIError):
                        detail["status"] = exc.status
                    return {"isError": True, "content": [{"type": "text", "text": _json_dumps(self._sanitize_metadata(detail))}]}
        return self.call_tool(name, arguments)

    # ---- 工具具体实现 ----

    def _t_list_workspaces(self, _self, args: dict[str, Any]) -> dict[str, Any]:
        listing = self.workspaces.listing()
        if args.get("only_with_databases"):
            listing = {
                **listing,
                "directories": [d for d in listing.get("directories", []) if d.get("database_count", 0) > 0],
            }
        return listing

    def _t_list_databases(self, _self, args: dict[str, Any]) -> dict[str, Any]:
        ws = _optional_str(args, "workspace")
        with self._use_context(ws) as (_ctx, manager, _mgmt):
            if args.get("include_file_details"):
                return manager.database_files()
            return manager.databases()

    def _t_create_directory(self, _self, args: dict[str, Any]) -> dict[str, Any]:
        ws = _optional_str(args, "workspace")
        name = _require_str(args, "name")
        return self.workspaces.create_directory(ws or ".", name)

    def _t_create_database(self, _self, args: dict[str, Any]) -> dict[str, Any]:
        ws = _optional_str(args, "workspace")
        payload: dict[str, Any] = {"name": _require_str(args, "name")}
        if args.get("chn_name"):
            payload["chn_name"] = str(args["chn_name"])
        if args.get("first_table"):
            payload["first_table"] = str(args["first_table"])
        if isinstance(args.get("tables"), list):
            payload["tables"] = args["tables"]
        started = time.perf_counter()
        with self._use_context(ws) as (_ctx, manager, _mgmt):
            try:
                res = manager.create_database_file(payload)
                if hasattr(self.workspaces, "invalidate_listing"):
                    self.workspaces.invalidate_listing()
                self._audit(manager, category="structure", operation="新建数据库", status="success",
                            table=None, duration_ms=(time.perf_counter() - started) * 1000,
                            tool_name="rtdb_create_database", result=res)
                return res
            except Exception as err:
                self._audit(manager, category="structure", operation="新建数据库", status="failure",
                            table=None, duration_ms=(time.perf_counter() - started) * 1000,
                            tool_name="rtdb_create_database", error=err)
                raise

    def _t_service_info(self, _self, args: dict[str, Any]) -> dict[str, Any]:
        ws = _optional_str(args, "workspace")
        db = _optional_str(args, "database") or None
        with self._use_context(ws, db) as (_ctx, manager, _mgmt):
            return {"ok": True, "readonly_mcp": self.readonly, **manager.info()}

    def _t_list_tables(self, _self, args: dict[str, Any]) -> dict[str, Any]:
        ws = _optional_str(args, "workspace")
        db = _require_str(args, "database")
        keyword = _optional_str(args, "keyword").lower()
        nonempty = bool(args.get("nonempty_only"))
        include_row_counts = True if args.get("include_row_counts") is None else bool(args.get("include_row_counts"))
        # 当请求 nonempty_only=true 时必须读取行数
        if nonempty:
            include_row_counts = True
        with self._use_context(ws, db) as (_ctx, manager, _mgmt):
            data = manager.tables(include_row_counts=include_row_counts)
            tables = list(data.get("tables", []))
            if keyword:
                tables = [
                    t for t in tables
                    if keyword in str(t.get("name", "")).lower()
                    or keyword in str((t.get("definition") or {}).get("head", {}).get("chn_name", "")).lower()
                ]
            if nonempty:
                tables = [t for t in tables if (t.get("row_count") or 0) > 0]
            # 返回面向 AI 更紧凑清晰的摘要，避免列出冗长全量列定义（单表详情用 rtdb_get_schema 获取）
            summary = []
            for t in tables:
                defn = t.get("definition") or {}
                cols = defn.get("columns") or []
                pks = [c.get("eng_name") for c in cols if c.get("primary_key")]
                entry = {
                    "name": t.get("name"),
                    "chn_name": (defn.get("head") or {}).get("chn_name", ""),
                    "row_count": t.get("row_count"),
                    "column_count": len(cols),
                    "primary_keys": pks,
                    "read_only": bool(t.get("read_only")),
                    "error": t.get("error"),
                }
                if t.get("row_count_approximate"):
                    entry["row_count_approximate"] = True
                summary.append(entry)
            return {"database": db, "total": len(summary), "tables": summary}

    def _t_get_schema(self, _self, args: dict[str, Any]) -> dict[str, Any]:
        ws = _optional_str(args, "workspace")
        db = _require_str(args, "database")
        table_name = _require_str(args, "table")
        with self._use_context(ws, db) as (_ctx, manager, _mgmt):
            with manager.session(table_name) as table, table._read_transaction() as conn:
                definition = table.definition.to_mapping()
                row_count, row_count_approx = manager._fast_row_count(table, conn)
            res = {
                "database": db,
                "table": table_name,
                "schema_version": fingerprint(definition),
                "row_count": row_count,
                "read_only": bool(getattr(table, "read_only", False)),
                "definition": definition,
            }
            if row_count_approx:
                res["row_count_approximate"] = True
            return res

    def _t_create_table(self, _self, args: dict[str, Any]) -> dict[str, Any]:
        ws = _optional_str(args, "workspace")
        db = _require_str(args, "database")
        definition = args.get("definition")
        if not isinstance(definition, dict):
            raise APIError(400, "definition 必须是表定义对象")
        head = definition.get("head")
        if not isinstance(head, dict) or not head.get("eng_name"):
            raise APIError(400, "definition.head.eng_name 不能为空")
        table_name = str(head["eng_name"]).strip()
        started = time.perf_counter()
        with self._use_context(ws, db) as (_ctx, manager, _mgmt):
            try:
                res = manager.save_schema(table_name, {"definition": definition, "creating": True}, creating=True)
                self._audit(manager, category="structure", operation="添加表结构", status="success",
                            table=table_name, duration_ms=(time.perf_counter() - started) * 1000,
                            tool_name="rtdb_create_table", result=res)
                return res
            except Exception as err:
                self._audit(manager, category="structure", operation="添加表结构", status="failure",
                            table=table_name, duration_ms=(time.perf_counter() - started) * 1000,
                            tool_name="rtdb_create_table", error=err)
                raise

    def _t_preview_schema_change(self, _self, args: dict[str, Any]) -> dict[str, Any]:
        ws = _optional_str(args, "workspace")
        db = _require_str(args, "database")
        table_name = _require_str(args, "table")
        definition = args.get("definition")
        version = _require_str(args, "version")
        if not isinstance(definition, dict):
            raise APIError(400, "definition 必须是表定义对象")
        with self._use_context(ws, db) as (_ctx, manager, _mgmt):
            return preview_schema_change(manager, table_name, {"definition": definition, "version": version})

    def _t_update_schema(self, _self, args: dict[str, Any]) -> dict[str, Any]:
        ws = _optional_str(args, "workspace")
        db = _require_str(args, "database")
        table_name = _require_str(args, "table")
        definition = args.get("definition")
        version = _require_str(args, "version")
        if not isinstance(definition, dict):
            raise APIError(400, "definition 必须是表定义对象")
        started = time.perf_counter()
        with self._use_context(ws, db) as (_ctx, manager, _mgmt):
            try:
                res = manager.save_schema(table_name, {"definition": definition, "version": version}, creating=False)
                self._audit(manager, category="structure", operation="修改表结构", status="success",
                            table=table_name, duration_ms=(time.perf_counter() - started) * 1000,
                            tool_name="rtdb_update_schema", result=res)
                return res
            except Exception as err:
                self._audit(manager, category="structure", operation="修改表结构", status="failure",
                            table=table_name, duration_ms=(time.perf_counter() - started) * 1000,
                            tool_name="rtdb_update_schema", error=err)
                raise

    def _t_delete_empty_table(self, _self, args: dict[str, Any]) -> dict[str, Any]:
        ws = _optional_str(args, "workspace")
        db = _require_str(args, "database")
        table_name = _require_str(args, "table")
        confirm = _require_str(args, "confirm")
        version = _require_str(args, "version")
        started = time.perf_counter()
        with self._use_context(ws, db) as (_ctx, manager, _mgmt):
            try:
                res = manager.drop(table_name, {"confirm": confirm, "version": version})
                self._audit(manager, category="structure", operation="删除空表结构", status="success",
                            table=table_name, duration_ms=(time.perf_counter() - started) * 1000,
                            tool_name="rtdb_delete_empty_table", result=res)
                return res
            except Exception as err:
                self._audit(manager, category="structure", operation="删除空表结构", status="failure",
                            table=table_name, duration_ms=(time.perf_counter() - started) * 1000,
                            tool_name="rtdb_delete_empty_table", error=err)
                raise

    def _t_query_rows(self, _self, args: dict[str, Any]) -> dict[str, Any]:
        ws = _optional_str(args, "workspace")
        db = _require_str(args, "database")
        table_name = _require_str(args, "table")
        limit = _optional_int(args, "limit", 50, minimum=1, maximum=500)
        offset = _optional_int(args, "offset", 0, minimum=0)
        query = {
            "where": _optional_str(args, "where"),
            "order": _optional_str(args, "order"),
            "limit": limit,
            "offset": offset,
        }
        with self._use_context(ws, db) as (_ctx, _manager, mgmt):
            return mgmt.rows(table_name, query, fast_count=True)

    def _t_execute_sql(self, _self, args: dict[str, Any]) -> dict[str, Any]:
        ws = _optional_str(args, "workspace")
        db = _require_str(args, "database")
        table_name = _require_str(args, "table")
        sql_text = _require_str(args, "sql")
        limit = _optional_int(args, "limit", 100, minimum=1, maximum=500)
        offset = _optional_int(args, "offset", 0, minimum=0)
        payload: dict[str, Any] = {"sql": sql_text, "limit": limit, "offset": offset, "fast_count": True}
        if args.get("confirm"):
            payload["confirm"] = str(args["confirm"])
        if args.get("_force_readonly") or self.readonly:
            payload["readonly_only"] = True
        first = sql_text.lstrip().split(None, 1)[0].upper() if sql_text.strip() else ""
        is_write = first not in ("SELECT", "WITH")
        started = time.perf_counter()
        with self._use_context(ws, db) as (_ctx, manager, mgmt):
            try:
                res = mgmt.sql(table_name, payload)
                if is_write:
                    self._audit(manager, category="data", operation="执行写入 SQL", status="success",
                                table=table_name, duration_ms=(time.perf_counter() - started) * 1000,
                                tool_name="rtdb_execute_sql", result=res)
                return res
            except Exception as err:
                self._audit(manager, category="data", operation="执行 SQL", status="failure",
                            table=table_name, duration_ms=(time.perf_counter() - started) * 1000,
                            tool_name="rtdb_execute_sql", error=err)
                raise

    def _t_explain_sql(self, _self, args: dict[str, Any]) -> dict[str, Any]:
        ws = _optional_str(args, "workspace")
        db = _require_str(args, "database")
        table_name = _require_str(args, "table")
        sql_text = _require_str(args, "sql")
        with self._use_context(ws, db) as (_ctx, manager, _mgmt):
            return query_plan(manager, table_name, {"sql": sql_text})

    def _t_export_data(self, _self, args: dict[str, Any]) -> dict[str, Any]:
        ws = _optional_str(args, "workspace")
        db = _require_str(args, "database")
        table_name = _require_str(args, "table")
        fmt = _optional_str(args, "format", "json").lower()
        if fmt not in ("csv", "json"):
            raise APIError(400, "format 仅支持 csv 或 json")
        sql_text = _optional_str(args, "sql") or f'SELECT * FROM "{table_name}"'
        max_chars = _optional_int(args, "max_chars", DEFAULT_EXPORT_MAX_CHARS, minimum=1000, maximum=1_000_000)
        payload: dict[str, Any] = {"sql": sql_text, "format": fmt}
        if isinstance(args.get("columns"), list):
            payload["columns"] = [str(c) for c in args["columns"]]
        with self._use_context(ws, db) as (_ctx, _manager, mgmt):
            res = mgmt.sql_export(table_name, payload)
            text = res.get("text", "")
            truncated = len(text) > max_chars
            if truncated:
                text = text[:max_chars] + "\n... (内容已按 max_chars 截断)"
            return {
                "filename": res.get("filename"),
                "format": fmt,
                "count": res.get("count"),
                "truncated": truncated,
                "total_chars": len(res.get("text", "")),
                "text": text,
            }

    def _t_insert_rows(self, _self, args: dict[str, Any]) -> dict[str, Any]:
        ws = _optional_str(args, "workspace")
        db = _require_str(args, "database")
        table_name = _require_str(args, "table")
        rows = args.get("rows")
        if not isinstance(rows, list) or not rows:
            raise APIError(400, "rows 必须是非空记录对象数组")
        started = time.perf_counter()
        with self._use_context(ws, db) as (_ctx, manager, _mgmt):
            try:
                res = manager.insert(table_name, {"rows": rows})
                self._audit(manager, category="data", operation="新增数据", status="success",
                            table=table_name, duration_ms=(time.perf_counter() - started) * 1000,
                            tool_name="rtdb_insert_rows", result=res)
                return res
            except Exception as err:
                self._audit(manager, category="data", operation="新增数据", status="failure",
                            table=table_name, duration_ms=(time.perf_counter() - started) * 1000,
                            tool_name="rtdb_insert_rows", error=err)
                raise

    def _t_edit_cells(self, _self, args: dict[str, Any]) -> dict[str, Any]:
        ws = _optional_str(args, "workspace")
        db = _require_str(args, "database")
        table_name = _require_str(args, "table")
        raw_edits = args.get("edits") if isinstance(args.get("edits"), list) else []
        creates = args.get("creates") if isinstance(args.get("creates"), list) else []
        if not raw_edits and not creates:
            raise APIError(400, "请至少提供 edits 或 creates 之一")
        # 兼容扁平 {key, version, stable_version, values, base_values, force} 与标准 {ref: {...}, values, ...} 两种写法
        changes = []
        for item in raw_edits:
            if not isinstance(item, dict):
                raise APIError(400, "edits 中每项必须是对象")
            if isinstance(item.get("ref"), dict):
                ref = dict(item["ref"])
            else:
                ref = {
                    "key": item.get("key"),
                    "version": item.get("version"),
                }
                if item.get("stable_version") is not None:
                    ref["stable_version"] = item.get("stable_version")
            change: dict[str, Any] = {"ref": ref, "values": item.get("values")}
            if item.get("base_values") is not None:
                if not isinstance(item.get("base_values"), dict):
                    raise APIError(400, "edits[].base_values 必须是字段原值对象")
                change["base_values"] = item["base_values"]
            if item.get("force"):
                change["force"] = True
            changes.append(change)
        payload: dict[str, Any] = {"changes": changes, "inserts": creates}
        if args.get("force"):
            payload["force"] = True
        started = time.perf_counter()
        with self._use_context(ws, db) as (_ctx, manager, mgmt):
            try:
                res = mgmt.cell_edits(table_name, payload)
                self._audit(manager, category="data", operation="批量编辑单元格", status="success",
                            table=table_name, duration_ms=(time.perf_counter() - started) * 1000,
                            tool_name="rtdb_edit_cells", result=res)
                return res
            except Exception as err:
                self._audit(manager, category="data", operation="批量编辑单元格", status="failure",
                            table=table_name, duration_ms=(time.perf_counter() - started) * 1000,
                            tool_name="rtdb_edit_cells", error=err)
                raise

    def _t_delete_rows(self, _self, args: dict[str, Any]) -> dict[str, Any]:
        ws = _optional_str(args, "workspace")
        db = _require_str(args, "database")
        table_name = _require_str(args, "table")
        records = args.get("records")
        if not isinstance(records, list) or not records:
            raise APIError(400, "records 必须是非空引用数组（含 key 与 version）")
        payload: dict[str, Any] = {"records": records}
        if args.get("force"):
            payload["force"] = True
        started = time.perf_counter()
        with self._use_context(ws, db) as (_ctx, manager, _mgmt):
            try:
                res = manager.delete_rows(table_name, payload)
                self._audit(manager, category="data", operation="删除数据", status="success",
                            table=table_name, duration_ms=(time.perf_counter() - started) * 1000,
                            tool_name="rtdb_delete_rows", result=res)
                return res
            except Exception as err:
                self._audit(manager, category="data", operation="删除数据", status="failure",
                            table=table_name, duration_ms=(time.perf_counter() - started) * 1000,
                            tool_name="rtdb_delete_rows", error=err)
                raise

    def _t_clear_table(self, _self, args: dict[str, Any]) -> dict[str, Any]:
        ws = _optional_str(args, "workspace")
        db = _require_str(args, "database")
        table_name = _require_str(args, "table")
        confirm = _require_str(args, "confirm")
        payload: dict[str, Any] = {"confirm": confirm}
        if args.get("expected_count") is not None:
            payload["expected_count"] = _optional_int(args, "expected_count", 0, minimum=0)
        if args.get("version"):
            payload["version"] = str(args["version"])
        started = time.perf_counter()
        with self._use_context(ws, db) as (_ctx, manager, mgmt):
            try:
                res = mgmt.clear(table_name, payload) if payload.get("version") else manager.clear(table_name, payload)
                self._audit(manager, category="data", operation="清空表数据", status="success",
                            table=table_name, duration_ms=(time.perf_counter() - started) * 1000,
                            tool_name="rtdb_clear_table", result=res)
                return res
            except Exception as err:
                self._audit(manager, category="data", operation="清空表数据", status="failure",
                            table=table_name, duration_ms=(time.perf_counter() - started) * 1000,
                            tool_name="rtdb_clear_table", error=err)
                raise

    def _t_import_data(self, _self, args: dict[str, Any]) -> dict[str, Any]:
        ws = _optional_str(args, "workspace")
        db = _require_str(args, "database")
        table_name = _require_str(args, "table")
        fmt = _require_str(args, "format").lower()
        text = _require_str(args, "text")
        started = time.perf_counter()
        with self._use_context(ws, db) as (_ctx, manager, mgmt):
            try:
                res = mgmt.import_data(table_name, {"format": fmt, "text": text})
                self._audit(manager, category="data", operation="导入数据", status="success",
                            table=table_name, duration_ms=(time.perf_counter() - started) * 1000,
                            tool_name="rtdb_import_data", result=res)
                return res
            except Exception as err:
                self._audit(manager, category="data", operation="导入数据", status="failure",
                            table=table_name, duration_ms=(time.perf_counter() - started) * 1000,
                            tool_name="rtdb_import_data", error=err)
                raise

    def _t_check_table(self, _self, args: dict[str, Any]) -> dict[str, Any]:
        ws = _optional_str(args, "workspace")
        db = _require_str(args, "database")
        table_name = _require_str(args, "table")
        with self._use_context(ws, db) as (_ctx, manager, _mgmt):
            return manager.check(table_name)

    def _t_get_sample_trends(self, _self, args: dict[str, Any]) -> dict[str, Any]:
        ws = _optional_str(args, "workspace")
        db = _require_str(args, "database")
        since_ms = _optional_int(args, "since_ms", 0, minimum=0)
        with self._use_context(ws, db) as (ctx, manager, _mgmt):
            history = ctx.sample_trends.for_manager(manager)
            return history.get(since_ms)

    def _t_configure_sample_trends(self, _self, args: dict[str, Any]) -> dict[str, Any]:
        ws = _optional_str(args, "workspace")
        db = _require_str(args, "database")
        series = args.get("series")
        if not isinstance(series, list):
            raise APIError(400, "series 必须是采样点定义数组")
        payload: dict[str, Any] = {"series": series}
        if isinstance(args.get("settings"), dict):
            payload["settings"] = args["settings"]
        if args.get("version") is not None:
            payload["version"] = args["version"]
        started = time.perf_counter()
        with self._use_context(ws, db) as (ctx, manager, _mgmt):
            try:
                history = ctx.sample_trends.for_manager(manager)
                res = history.put(payload)
                self._audit(manager, category="system", operation="配置采样点定义", status="success",
                            table=None, duration_ms=(time.perf_counter() - started) * 1000,
                            tool_name="rtdb_configure_sample_trends", result={"series_count": len(series)})
                return res
            except Exception as err:
                self._audit(manager, category="system", operation="配置采样点定义", status="failure",
                            table=None, duration_ms=(time.perf_counter() - started) * 1000,
                            tool_name="rtdb_configure_sample_trends", error=err)
                raise

    def _t_query_logs(self, _self, args: dict[str, Any]) -> dict[str, Any]:
        ws = _optional_str(args, "workspace")
        db = _optional_str(args, "database") or None
        page = _optional_int(args, "page", 1, minimum=1)
        page_size = _optional_int(args, "page_size", 30, minimum=1, maximum=200)
        with self._use_context(ws, db) as (_ctx, manager, _mgmt):
            delivery = getattr(manager, "audit_delivery", None)
            if delivery:
                delivery.drain(1, database_file=manager.database_file)
            res = manager.audit_log.query(
                date_value=_optional_str(args, "date"),
                page=page,
                page_size=page_size,
                category=_optional_str(args, "category"),
                status=_optional_str(args, "status"),
                keyword=_optional_str(args, "keyword"),
                table=_optional_str(args, "table"),
                operation="",
            )
            return {**res, "config": manager.audit_log.config()}

    def _t_ops_overview(self, _self, args: dict[str, Any]) -> dict[str, Any]:
        ws = _optional_str(args, "workspace")
        with self._use_context(ws) as (ctx, manager, _mgmt):
            files = manager.database_files()
            storage = manager.storage_maintenance.preview()
            delivery = getattr(manager, "audit_delivery", None)
            tasks = ctx.tasks.recent() if hasattr(ctx, "tasks") and ctx.tasks is not None else []
            return {
                "workspace": ws or ".",
                "readonly_mcp": self.readonly,
                "databases": files.get("files", []),
                "storage": storage,
                "audit_delivery": delivery.status() if delivery else {"pending_databases": [], "error": None},
                "recent_tasks": tasks[:10],
            }

    def _t_list_runtime_log_files(self, _self, args: dict[str, Any]) -> dict[str, Any]:
        ws = _optional_str(args, "workspace")
        date_str = _optional_str(args, "date")
        filename = _optional_str(args, "filename")
        with self._use_context(ws) as (_ctx, manager, _mgmt):
            rlog = manager.runtime_log
            listing = rlog.list_files(date_str=date_str, name_filter=filename)
            files = listing.get("files") or []
            total_bytes = sum(int(f.get("size") or 0) for f in rlog.list_files().get("files") or [])
            matched_bytes = sum(int(f.get("size") or 0) for f in files)
            return {
                **listing,
                "matched_files": len(files),
                "total_bytes": total_bytes,
                "matched_bytes": matched_bytes,
            }

    def _t_query_runtime_logs(self, _self, args: dict[str, Any]) -> dict[str, Any]:
        ws = _optional_str(args, "workspace")
        date_str = _optional_str(args, "date")
        filename = _optional_str(args, "filename")
        keyword = _optional_str(args, "keyword")
        level = _optional_str(args, "level")
        log_type = _optional_str(args, "log_type")
        limit = _optional_int(args, "limit", 200, minimum=1, maximum=2000)
        order = _optional_str(args, "order", "desc").lower()
        if order not in ("desc", "asc"):
            raise APIError(400, "order 仅支持 desc 或 asc")
        if filename and ("/" in filename or "\\" in filename or ".." in filename):
            raise APIError(400, "无效的日志文件名")
        with self._use_context(ws) as (_ctx, manager, _mgmt):
            rlog = manager.runtime_log
            # 精确 .log 文件名走 file_name，否则按名称子串过滤匹配最新文件
            file_name_arg = filename if filename.lower().endswith(".log") else ""
            name_filter_arg = "" if file_name_arg else filename
            try:
                return rlog.read_logs(
                    file_name=file_name_arg,
                    date_str=date_str,
                    name_filter=name_filter_arg,
                    level=level,
                    log_type=log_type,
                    keyword=keyword,
                    limit=limit,
                    order=order,
                )
            except ValueError as err:
                raise APIError(400, str(err)) from err
            except FileNotFoundError as err:
                raise APIError(404, str(err)) from err

    def _t_get_runtime_log_policy(self, _self, args: dict[str, Any]) -> dict[str, Any]:
        ws = _optional_str(args, "workspace")
        with self._use_context(ws) as (_ctx, manager, _mgmt):
            rlog = manager.runtime_log
            cfg = rlog.get_config()
            listing = rlog.list_files()
            files = listing.get("files") or []
            return {
                **cfg,
                "min_retention_days": MIN_RETENTION_DAYS,
                "max_retention_days": MAX_RETENTION_DAYS,
                "file_count": len(files),
                "total_bytes": sum(int(f.get("size") or 0) for f in files),
                "dates": listing.get("dates") or [],
            }

    def _t_set_runtime_log_retention(self, _self, args: dict[str, Any]) -> dict[str, Any]:
        ws = _optional_str(args, "workspace")
        days = _optional_int(
            args,
            "retention_days",
            DEFAULT_RETENTION_DAYS,
            minimum=MIN_RETENTION_DAYS,
            maximum=MAX_RETENTION_DAYS,
        )
        started = time.perf_counter()
        with self._use_context(ws) as (_ctx, manager, _mgmt):
            rlog = manager.runtime_log
            try:
                updated = rlog.set_retention_days(days)
                cleanup = rlog.cleanup_expired(force=True)
                listing = rlog.list_files()
                files = listing.get("files") or []
                res = {
                    "ok": True,
                    **updated,
                    "cleanup": cleanup,
                    "file_count": len(files),
                    "total_bytes": sum(int(f.get("size") or 0) for f in files),
                }
                self._audit(
                    manager,
                    category="system",
                    operation="设置运行日志保留策略",
                    status="success",
                    table=None,
                    duration_ms=(time.perf_counter() - started) * 1000,
                    tool_name="rtdb_set_runtime_log_retention",
                    result={"retention_days": days, "removed_files": cleanup.get("removed_files", 0)},
                )
                return res
            except ValueError as err:
                raise APIError(400, str(err)) from err
            except Exception as err:
                self._audit(
                    manager,
                    category="system",
                    operation="设置运行日志保留策略",
                    status="failure",
                    table=None,
                    duration_ms=(time.perf_counter() - started) * 1000,
                    tool_name="rtdb_set_runtime_log_retention",
                    error=err,
                )
                raise
