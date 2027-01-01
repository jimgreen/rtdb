# RTDB 实时数据库与管理平台

RTDB 是一套面向工业与能源系统的实时数据库引擎、Web 管理终端及标准 MCP 服务。核心引擎、Web 服务与 MCP 服务均基于 **Python 3.11+ 标准库零外部依赖**实现，原生支持 **SQLite**（默认）、**File-Mapped（定长二进制内存映射）** 与 **Redis**（可选）三种存储后端。

## 核心模块与目录结构

| 目录 / 文件 | 职责说明 |
| :--- | :--- |
| `core/` | 三大存储引擎核心：`sqlite_db.py`（WAL + 内置结构表 + 集中写进程）、`file_mapped_db.py`（mmap 定长槽位 + 二进制 redo WAL + 跨进程热同步）、`redis_db.py`（可选 Lua 事务后端）、`table_schema.py`、`definition_files.py`、`stream_efile.py` |
| `web/` | SQLite Web 管理终端（`sqlite_server.py`、`sqlite_service.py`、`management.py`、`sqlite_static/`）、通用/文件映射 Web 入口（`server.py`、`static/`）、标准 MCP 服务端与工具集（`mcp_server.py`、`mcp_tools.py`）、后台任务账本（`tasks.py`、`task_store.py`）、写回执与审计（`write_receipts.py`、`audit.py`、`runtime_log.py`）、工作区沙箱（`workspace.py`）、后台守护（`web_daemon.py`）与 TLS（`web_tls.py`） |
| `config.py` | 统一运行配置入口，自动继承全平台 `D:\codex\config.py` |
| `start.ps1` | Windows 快速启动脚本（默认后台脱离运行 `web.sqlite_server`） |
| `pyproject.toml` | 包元信息、可选扩展依赖组及控制台入口点（`rtdb-web` / `rtdb-server` / `rtdb-mcp`） |
| `docs/` | 操作手册构建脚本与生成文档（`rtdb-manual.html` / `rtdb-manual.pdf`） |
| `benchmarks/` | 三后端性能对照、分页/渲染/写回执/工作流基准与 Playwright 验证脚本 |
| `tests/` | 运行日志策略等根目录测试（核心与 Web 单元测试分别位于 `core/test_*.py` 与 `web/test_*.py`） |

## 环境与配置

- **基础运行**：Python >= 3.11，**零第三方强制依赖**即可运行 SQLite / File-Mapped 内核、Web 管理终端与 MCP 服务。
- **可选扩展依赖**（按需安装）：

```powershell
# 结构化字段（list / dict / json）与 Excel 增强读写（未安装时内置纯 Python 编解码器仍可用）
python -m pip install -r requirements.txt

# 或按 pyproject.toml 扩展组安装（structured / excel / redis / full / dev）
python -m pip install -e ".[full]"
```

### 统一配置与工作区约定

RTDB 自动从 `D:\codex\config.py` 继承全局配置，默认直接浏览整个 `WORKSPACE`（`runtime=""`、`scene=""`），可在 Web 与 MCP 中按 `<scene>/<runtime>` 工作区层级（如 `qinling/realtime/sqldb/...`，含规范模型文件 `devices.svg` / `devices.e`）安全切换目录与数据库文件。

| 配置项 | CLI 参数 | 环境变量 | 默认值 |
| :--- | :--- | :--- | :--- |
| 工作区根目录 | `--workspace` / `--workspace-dir` / `--workspace-root` | `RTDB_WORKSPACE` / `RTDB_WORKSPACE_ROOT` | `../workspace`（`D:\codex\workspace`） |
| 运行态过滤 | `--runtime` / `--runtime-name` | `RTDB_RUNTIME` / `RTDB_RUNTIME_NAME` | `""`（不限定） |
| 场景过滤 | `--scene` / `--scene-name` | `RTDB_SCENE` / `RTDB_SCENE_NAME` | `""`（不限定） |
| 监听主机 | `--host` | `RTDB_HOST` | `127.0.0.1` |
| SQLite Web 端口 | `--port` | `RTDB_SQLITE_PORT` / `RTDB_PORT` | `8878` |
| 通用 Web 端口 | `--port` | `RTDB_WEB_PORT` | `8877` |

## 快速启动与端口

| 入口 | 默认端口 | 说明 |
| :--- | :--- | :--- |
| `.\start.ps1` / `python -B -m web.sqlite_server` / `rtdb-web` | `8878` | SQLite Web 管理终端（内置 `/mcp` 与 `/api/mcp` Streamable HTTP MCP 端点） |
| `python -B -m web.server --engine sqlite\|file_mapped` / `rtdb-server` | `8877` | 通用 Web 服务入口（默认 SQLite 内核，显式传 `--engine file_mapped` 切至文件映射页面） |
| `python -B -m web.mcp_server` / `rtdb-mcp` | stdio | 独立 Stdio 模式 MCP 服务（供本地 AI 客户端直连） |

启动示例：

```powershell
# 推荐：使用脚本后台启动 SQLite Web 管理终端（关闭终端后继续运行，默认 127.0.0.1:8878）
.\start.ps1

# 前台运行（便于查看控制台输出）
.\start.ps1 -Foreground

# 直接通过模块启动并指定工作区与端口
python -B -m web.sqlite_server --host 127.0.0.1 --port 8878 --workspace-dir D:\codex\workspace

# 启用通用入口（默认 8877）或指定只读 MCP 模式
python -B -m web.server --engine sqlite --host 127.0.0.1 --port 8877 --workspace-dir D:\codex\workspace
```

> Web 端支持表索引检索、表结构在线迁移与索引配置、单行 SQL 查询/写入、乐观锁单元格批量编辑与撤销重做、IndexedDB 本地草稿恢复、dbdef / E 文件与 CSV / JSON 导入导出、采样趋势曲线、后台长任务与持久化审计/运行日志查看。

## MCP 服务

`web/mcp_server.py` 与 `web/mcp_tools.py` 基于 Python 标准库实现了完整 **MCP JSON-RPC 2.0 服务端**：

- **协议版本**：原生支持 **`2026-07-28` 无状态协议**（含 `server/discover` 方法、`resultType` / `_meta` 标准信封与协议头校验），向下兼容 `2025-11-25`、`2025-06-18`、`2025-03-26`、`2024-11-05`。
- **双传输模式**：
  - **Streamable HTTP**：已内置挂载至 `web.sqlite_server` 的 **`/mcp`** 与 **`/api/mcp`** 路由（默认 `http://127.0.0.1:8878/mcp` 与 `http://127.0.0.1:8878/api/mcp`），支持 `POST` / `GET` / `DELETE` 与可选只读限制。
  - **Stdio 模式**：独立进程直连本地 AI 客户端（日志输出至 `stderr`，`stdout` 仅输出 JSON-RPC 帧）：

```powershell
python -B -m web.mcp_server --workspace-dir D:\codex\workspace
# 严格只读模式（拒绝所有写操作工具）
python -B -m web.mcp_server --workspace-dir D:\codex\workspace --readonly
```

- **内置能力（29 个 Tools + 2 个 Prompts）**：
  - **工作区与库管理**：`rtdb_list_workspaces`、`rtdb_list_databases`、`rtdb_create_directory`、`rtdb_create_database`、`rtdb_service_info`
  - **表结构与迁移**：`rtdb_list_tables`、`rtdb_get_schema`、`rtdb_create_table`、`rtdb_preview_schema_change`、`rtdb_update_schema`、`rtdb_delete_empty_table`、`rtdb_check_table`
  - **查询与安全写操作**：`rtdb_query_rows`、`rtdb_execute_sql`、`rtdb_explain_sql`、`rtdb_export_data`、`rtdb_insert_rows`、`rtdb_edit_cells`（支持乐观锁 `version` 与易变运行列忽略透传）、`rtdb_delete_rows`、`rtdb_clear_table`、`rtdb_import_data`
  - **采样趋势与审计**：`rtdb_get_sample_trends`、`rtdb_configure_sample_trends`、`rtdb_query_logs`、`rtdb_ops_overview`
  - **运行日志工具**：`rtdb_list_runtime_log_files`、`rtdb_query_runtime_logs`、`rtdb_get_runtime_log_policy`、`rtdb_set_runtime_log_retention`
  - **内置 Prompts**：`rtdb_inspect_database`、`rtdb_safe_edit_workflow`

## 测试验证

```powershell
# 核心引擎回归测试（SQLite / File-Mapped / Schema / 多库 / 集中写进程）
python -B -m unittest core.test_table_schema core.test_sqlite_db core.test_sqlite_writer `
  core.test_sqlite_multi_database core.test_file_mapped_db core.test_file_mapped_writer -q

# Web 管理终端、工作区、后台守护与 MCP 协议回归测试
python -B -m unittest web.test_config web.test_workspace web.test_server web.test_sqlite_server `
  web.test_management web.test_mcp_server web.test_web_daemon tests.test_runtime_log -q

# 可选：Redis 实机集成测试（需提供独立 Redis 7+ 实例）
$env:RTDB_TEST_REDIS_URL = "redis://127.0.0.1:6390/0"
python -B -m unittest core.test_redis_db -v
```

## 延伸文档

- [核心引擎说明（File-Mapped / Redis / SQLite）](core/README.md)
- [Web 管理终端与 API 详细说明](web/README.md)
- [性能基准与验证说明](benchmarks/README.md)
