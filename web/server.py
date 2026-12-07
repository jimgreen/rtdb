"""Dependency-free HTTP service for RTDB definitions and rows.

Run from the repository root with ``python -m web.server`` or directly with
``python web/server.py``.  The service uses Python's threaded standard-library
HTTP server, so it does not add a Flask/FastAPI dependency to this small data
store.
"""

from __future__ import annotations

import argparse
import gzip
import json
import mimetypes
import os
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Mapping, Optional
from urllib.parse import parse_qs, unquote, urlsplit

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import FileMappedDatabase, SchemaError, TableDefinition
from core.file_mapped_db import StorageError
from web.errors import APIError
from web.manual_docs import serve_manual_response
from web.web_daemon import maybe_daemonize


MAX_JSON_BYTES = 16 * 1024 * 1024
MAX_SELECT_LIMIT = 100000
STATIC_ROOT = Path(__file__).resolve().parent / "static"
_LOCAL_HOST_RE = re.compile(r"^(?:127\.0\.0\.1|localhost|\[::1\])(?::(\d{1,5}))?$", re.IGNORECASE)
_HOST_UNSAFE_RE = re.compile(r"[@\s\x00-\x1f]")
_CLIENT_DISCONNECT_ERRORS = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)


def _is_valid_local_host(host: str) -> bool:
    if not isinstance(host, str) or not host or _HOST_UNSAFE_RE.search(host):
        return False
    match = _LOCAL_HOST_RE.fullmatch(host)
    if not match:
        return False
    if match.group(1) is not None:
        port = int(match.group(1))
        if not 1 <= port <= 65535:
            return False
    return True


def _definition_json(definition: TableDefinition) -> dict[str, Any]:
    return definition.to_mapping()


def _parse_int(value: Optional[str], field: str, *, default: Optional[int] = None, minimum: Optional[int] = None) -> Optional[int]:
    if value is None or value == "":
        return default
    try:
        result = int(value)
    except ValueError as exc:
        raise APIError(400, f"{field} must be an integer") from exc
    if minimum is not None and result < minimum:
        raise APIError(400, f"{field} must be at least {minimum}")
    return result


def _path_index(value: str) -> int:
    try:
        return int(value)
    except ValueError as exc:
        raise APIError(400, "row index must be an integer") from exc


class RTDBWebApp:
    """Application object containing the storage paths and REST handlers."""

    def __init__(
        self,
        root: Optional[os.PathLike[str] | str] = None,
        *,
        data_dir: Optional[os.PathLike[str] | str] = None,
        schema_dir: Optional[os.PathLike[str] | str] = None,
    ) -> None:
        base = Path(root).expanduser().resolve() if root is not None else Path(__file__).resolve().parents[1]
        self.data_dir = Path(data_dir).expanduser().resolve() if data_dir is not None else base / "dat"
        self.schema_dir = Path(schema_dir).expanduser().resolve() if schema_dir is not None else base / "def" / "table"
        self.schema_dir.mkdir(parents=True, exist_ok=True)
        self.db = FileMappedDatabase(self.data_dir, schema_directory=self.schema_dir)
        self._definition_lock = threading.RLock()

    def _name(self, name: str) -> str:
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            raise APIError(400, "table name must be an English identifier")
        return name

    def _definition(self, name: str) -> Optional[TableDefinition]:
        name = self._name(name)
        path = self.schema_dir / f"{name}.json"
        if not path.exists():
            return None
        try:
            return TableDefinition.from_json_file(path)
        except SchemaError as exc:
            raise APIError(422, str(exc)) from exc

    def list_definitions(self) -> list[dict[str, Any]]:
        result = []
        for name in sorted(self.db.schema_registry.names() if self.db.schema_registry is not None else ()):
            definition = self._definition(name)
            if definition is not None:
                result.append({
                    "name": name,
                    "row_count": len(self.db.table(name)),
                    "definition": _definition_json(definition),
                })
        return result

    def get_definition(self, name: str) -> dict[str, Any]:
        name = self._name(name)
        definition = self._definition(name)
        if definition is None:
            raise APIError(404, f"table definition not found: {name}")
        return {"name": name, "definition": _definition_json(definition)}

    def save_definition(self, name: str, payload: Mapping[str, Any], *, replace: bool) -> dict[str, Any]:
        name = self._name(name)
        with self._definition_lock:
            existing = self._definition(name)
            if existing is not None and not replace:
                raise APIError(409, f"table definition already exists: {name}")
            try:
                definition = TableDefinition.from_mapping(payload, self.schema_dir, name)
                current = self.db.table(name)
                definition.validate_rows(current.select())
                path = definition.to_json(self.schema_dir, overwrite=True)
            except SchemaError as exc:
                raise APIError(422, str(exc)) from exc
            except (OSError, TypeError, ValueError) as exc:
                raise APIError(400, str(exc)) from exc
            self.db.refresh_schema()
            return {"name": name, "path": str(path), "definition": _definition_json(definition)}

    def delete_definition(self, name: str, *, delete_data: bool = False) -> dict[str, Any]:
        name = self._name(name)
        with self._definition_lock:
            path = self.schema_dir / f"{name}.json"
            if not path.exists():
                raise APIError(404, f"table definition not found: {name}")
            table = self.db.table(name)
            if len(table) and not delete_data:
                raise APIError(409, "table contains data; pass delete_data=true to delete definition and data")
            path.unlink()
            if delete_data:
                table.path.unlink(missing_ok=True)
                table.lock_path.unlink(missing_ok=True)
            self.db.refresh_schema()
            return {"name": name, "deleted": True, "data_deleted": delete_data}

    @staticmethod
    def _where(value: Optional[str]) -> Any:
        if value is None or value == "":
            return None
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return value
        if not isinstance(parsed, (dict, list, str, int, float, bool)) and parsed is not None:
            raise APIError(400, "where must be a mapping or expression")
        return parsed

    def select_rows(self, name: str, query: Mapping[str, list[str]]) -> dict[str, Any]:
        table = self.db.table(self._name(name))
        where = self._where(query.get("where", [None])[0])
        order_by = query.get("order_by", [None])[0]
        columns_value = query.get("columns", [None])[0]
        columns = columns_value.split(",") if columns_value else None
        limit = _parse_int(query.get("limit", [None])[0], "limit", default=None, minimum=0)
        if limit is not None and limit > MAX_SELECT_LIMIT:
            raise APIError(400, f"limit must not exceed {MAX_SELECT_LIMIT}")
        offset = _parse_int(query.get("offset", [None])[0], "offset", default=0, minimum=0) or 0
        try:
            rows = table.select(where, columns=columns, order_by=order_by, limit=limit, offset=offset)
        except (ValueError, StorageError) as exc:
            raise APIError(400, str(exc)) from exc
        return {"table": table.name, "rows": rows, "count": len(rows), "offset": offset, "limit": limit}

    def insert_rows(self, name: str, payload: Any) -> dict[str, Any]:
        table = self.db.table(self._name(name))
        try:
            if isinstance(payload, Mapping) and isinstance(payload.get("rows"), list):
                count = table.insert_many(payload["rows"])
                return {"table": table.name, "inserted": count}
            if not isinstance(payload, Mapping):
                raise APIError(400, "POST data body must be a row object or {rows: []}")
            row_id = table.insert_one(payload)
            return {"table": table.name, "inserted": 1, "index": row_id, "row": table[row_id]}
        except APIError:
            raise
        except (TypeError, ValueError, SchemaError, StorageError) as exc:
            raise APIError(422, str(exc)) from exc

    def update_rows(self, name: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, Mapping) or not isinstance(payload.get("values"), Mapping):
            raise APIError(400, "PUT data body requires a values object and optional where/limit")
        table = self.db.table(self._name(name))
        try:
            changed = table.update(payload["values"], payload.get("where"), limit=payload.get("limit"))
        except (TypeError, ValueError, SchemaError, StorageError) as exc:
            raise APIError(422, str(exc)) from exc
        return {"table": table.name, "updated": changed}

    def delete_rows(self, name: str, payload: Optional[Mapping[str, Any]]) -> dict[str, Any]:
        payload = payload or {}
        if not isinstance(payload, Mapping):
            raise APIError(400, "DELETE data body must be an object")
        table = self.db.table(self._name(name))
        try:
            removed = table.delete(payload.get("where"), limit=payload.get("limit"))
        except (TypeError, ValueError, SchemaError, StorageError) as exc:
            raise APIError(422, str(exc)) from exc
        return {"table": table.name, "deleted": removed}

    def get_row(self, name: str, index: int) -> dict[str, Any]:
        table = self.db.table(self._name(name))
        try:
            return {"table": table.name, "index": index, "row": table[index]}
        except IndexError as exc:
            raise APIError(404, "row not found") from exc

    def replace_row(self, name: str, index: int, row: Any) -> dict[str, Any]:
        if not isinstance(row, Mapping):
            raise APIError(400, "row body must be an object")
        table = self.db.table(self._name(name))
        try:
            table[index] = row
            return {"table": table.name, "index": index, "row": table[index]}
        except IndexError as exc:
            raise APIError(404, "row not found") from exc
        except (TypeError, ValueError, SchemaError, StorageError) as exc:
            raise APIError(422, str(exc)) from exc

    def delete_row(self, name: str, index: int) -> dict[str, Any]:
        table = self.db.table(self._name(name))
        try:
            row = table.pop(index)
        except IndexError as exc:
            raise APIError(404, "row not found") from exc
        return {"table": table.name, "index": index, "row": row}


class RequestHandler(BaseHTTPRequestHandler):
    server_version = "RTDBWeb/1.0"
    protocol_version = "HTTP/1.1"

    @property
    def app(self) -> RTDBWebApp:
        return self.server.rtdb_app  # type: ignore[attr-defined]

    def _should_log_request(self, args: tuple[Any, ...]) -> bool:
        if os.environ.get("RTDB_ACCESS_LOG") == "1":
            return True
        if len(args) >= 2 and str(args[1]).startswith(("2", "3")):
            parts = str(args[0]).split(" ")
            if len(parts) >= 2 and parts[0] == "GET":
                path_only = urlsplit(parts[1]).path
                if path_only.startswith("/static/") or path_only in ("/", "/index.html", "/favicon.ico", "/api/health"):
                    return False
        return True

    def log_message(self, format: str, *args: Any) -> None:
        if not self._should_log_request(args):
            return
        sys.stderr.write("%s - - [%s] %s\n" % (self.address_string(), self.log_date_time_string(), format % args))

    def _maybe_gzip(self, body: bytes) -> tuple[bytes, bool]:
        if len(body) >= 1024 and "gzip" in self.headers.get("Accept-Encoding", "").lower():
            return gzip.compress(body, compresslevel=5), True
        return body, False

    def _send_json(self, status: int, payload: Any) -> None:
        raw_body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        body, compressed = self._maybe_gzip(raw_body)
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            if compressed:
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Vary", "Accept-Encoding")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)
        except _CLIENT_DISCONNECT_ERRORS:
            self.close_connection = True

    def _send_error(self, error: Exception) -> None:
        if isinstance(error, _CLIENT_DISCONNECT_ERRORS):
            self.close_connection = True
            return
        try:
            if isinstance(error, APIError):
                self._send_json(error.status, {"error": error.message, "details": error.details})
            elif isinstance(error, (ValueError, TypeError, SchemaError, StorageError)):
                self._send_json(422, {"error": str(error)})
            else:
                self._send_json(500, {"error": "internal server error", "details": str(error)})
        except _CLIENT_DISCONNECT_ERRORS:
            self.close_connection = True

    def _json_body(self) -> Any:
        if self.headers.get("Transfer-Encoding") is not None:
            self.close_connection = True
            raise APIError(501, "Transfer-Encoding is not supported; send Content-Length")
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except (ValueError, TypeError) as exc:
            raise APIError(400, "Content-Length must be a non-negative integer") from exc
        if length < 0:
            raise APIError(400, "Content-Length must be a non-negative integer")
        if length > 0 and self.headers.get("Content-Type") is not None:
            if self.headers.get_content_type() != "application/json":
                raise APIError(415, "Content-Type must be application/json")
        if length > MAX_JSON_BYTES:
            raise APIError(413, "request body is too large")
        old_timeout = self.connection.gettimeout()
        try:
            self.connection.settimeout(30)
            raw = self.rfile.read(length) if length else b"{}"
        finally:
            self.connection.settimeout(old_timeout)
        if length and len(raw) != length:
            raise APIError(400, "incomplete request body")
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise APIError(400, "request body must be valid UTF-8 JSON") from exc

    def _route(self) -> tuple[str, list[str], Mapping[str, list[str]]]:
        if self.headers.get("Transfer-Encoding") is not None:
            self.close_connection = True
            raise APIError(501, "Transfer-Encoding is not supported; send Content-Length")
        # 对齐 SQLite Web 安全策略：限制本机 Host 并拒绝跨站 Origin 访问。
        host = self.headers.get("Host", "")
        if _HOST_UNSAFE_RE.search(host):
            raise APIError(403, "disallowed Host")
        if self.server.server_address[0] in ("127.0.0.1", "::1"):
            if not _is_valid_local_host(host):
                raise APIError(403, "disallowed Host")
        origin = self.headers.get("Origin")
        if origin:
            try:
                origin_netloc = urlsplit(origin).netloc
            except ValueError as exc:
                raise APIError(403, "cross-origin access is not allowed") from exc
            if not host or origin_netloc != host:
                raise APIError(403, "cross-origin access is not allowed")
        parsed = urlsplit(self.path)
        parts = [unquote(item) for item in parsed.path.split("/") if item]
        return parsed.path, parts, parse_qs(parsed.query, keep_blank_values=True)

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self.send_header("Access-Control-Allow-Methods", "GET,POST,PUT,DELETE,OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self) -> None:
        try:
            path, parts, query = self._route()
            # Browsers request a favicon automatically.  Treat the optional
            # icon as an empty successful response so a clean management page
            # does not produce a spurious 404 in the browser console.
            if path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            if path in ("/manual", "/docs/manual", "/manual.html"):
                serve_manual_response(self, fmt="html", download=False)
                return
            if path in ("/manual/download", "/docs/manual/download"):
                fmt = query.get("format", ["html"])[0]
                serve_manual_response(self, fmt=fmt, download=True)
                return
            if path == "/manual.pdf":
                serve_manual_response(self, fmt="pdf", download=False)
                return
            if path == "/api/health":
                self._send_json(200, {"ok": True, "service": "rtdb"})
                return
            if parts and parts[0] == "api":
                if parts == ["api", "schemas"]:
                    self._send_json(200, {"schemas": self.app.list_definitions()})
                    return
                if len(parts) == 3 and parts[1] == "schemas":
                    self._send_json(200, self.app.get_definition(parts[2]))
                    return
                if len(parts) == 3 and parts[1] == "data":
                    self._send_json(200, self.app.select_rows(parts[2], query))
                    return
                if len(parts) == 4 and parts[1] == "data":
                    self._send_json(200, self.app.get_row(parts[2], _path_index(parts[3])))
                    return
                raise APIError(404, "route not found")
            self._send_static(path)
        except Exception as exc:
            self._send_error(exc)

    def do_POST(self) -> None:
        try:
            _, parts, _ = self._route()
            payload = self._json_body()
            if parts == ["api", "schemas"]:
                head = payload.get("head") if isinstance(payload, Mapping) else None
                name = head.get("eng_name") if isinstance(head, Mapping) else None
                if not isinstance(name, str):
                    raise APIError(400, "head.eng_name is required")
                self._send_json(201, self.app.save_definition(name, payload, replace=False))
                return
            if len(parts) == 3 and parts[0:2] == ["api", "data"]:
                self._send_json(201, self.app.insert_rows(parts[2], payload))
                return
            raise APIError(404, "route not found")
        except Exception as exc:
            self._send_error(exc)

    def do_PUT(self) -> None:
        try:
            _, parts, _ = self._route()
            payload = self._json_body()
            if len(parts) == 3 and parts[0:2] == ["api", "schemas"]:
                self._send_json(200, self.app.save_definition(parts[2], payload, replace=True))
                return
            if len(parts) == 3 and parts[0:2] == ["api", "data"]:
                self._send_json(200, self.app.update_rows(parts[2], payload))
                return
            if len(parts) == 4 and parts[0:2] == ["api", "data"]:
                self._send_json(200, self.app.replace_row(parts[2], _path_index(parts[3]), payload))
                return
            raise APIError(404, "route not found")
        except Exception as exc:
            self._send_error(exc)

    def do_DELETE(self) -> None:
        try:
            _, parts, query = self._route()
            payload = self._json_body() if self.headers.get("Content-Length") else {}
            if len(parts) == 3 and parts[0:2] == ["api", "schemas"]:
                delete_data = query.get("delete_data", ["false"])[0].strip().lower() in ("1", "true", "yes")
                self._send_json(200, self.app.delete_definition(parts[2], delete_data=delete_data))
                return
            if len(parts) == 3 and parts[0:2] == ["api", "data"]:
                self._send_json(200, self.app.delete_rows(parts[2], payload))
                return
            if len(parts) == 4 and parts[0:2] == ["api", "data"]:
                self._send_json(200, self.app.delete_row(parts[2], _path_index(parts[3])))
                return
            raise APIError(404, "route not found")
        except Exception as exc:
            self._send_error(exc)

    def _send_static(self, path: str) -> None:
        clean_path = unquote(path)
        relative = "index.html" if clean_path in {"", "/"} else clean_path.removeprefix("/")
        if relative == "static" or relative.startswith("static/"):
            relative = relative.removeprefix("static/")
        if ".." in Path(relative).parts:
            raise APIError(404, "file not found")
        target = (STATIC_ROOT / relative).resolve()
        if STATIC_ROOT.resolve() not in target.parents and target != STATIC_ROOT.resolve():
            raise APIError(404, "file not found")
        if not target.exists() or not target.is_file():
            raise APIError(404, "file not found")
        stat_info = target.stat()
        etag = f'"{stat_info.st_mtime_ns:x}-{stat_info.st_size:x}"'
        if_none_match = self.headers.get("If-None-Match", "")
        if etag in [part.strip() for part in if_none_match.split(",")]:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            return
        media = {
            ".html": "text/html; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".js": "text/javascript; charset=utf-8",
            ".json": "application/json; charset=utf-8",
            ".svg": "image/svg+xml; charset=utf-8",
        }.get(target.suffix.lower()) or (mimetypes.guess_type(target.name)[0] or "application/octet-stream")
        raw_body = target.read_bytes()
        body, compressed = self._maybe_gzip(raw_body)
        self.send_response(200)
        self.send_header("Content-Type", media)
        if compressed:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("ETag", etag)
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)


class FileMappedHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def server_close(self) -> None:
        super().server_close()
        app = getattr(self, "rtdb_app", None)
        if app is not None:
            app.db.close()


def create_server(
    host: Optional[str] = None,
    port: Optional[int] = None,
    *,
    root: Optional[os.PathLike[str] | str] = None,
    data_dir: Optional[os.PathLike[str] | str] = None,
    schema_dir: Optional[os.PathLike[str] | str] = None,
    engine: str = "sqlite",
    workspace_dir: Optional[os.PathLike[str] | str] = None,
    runtime: Optional[os.PathLike[str] | str] = None,
    scene: Optional[os.PathLike[str] | str] = None,
    strict_root: Optional[bool] = None,
    ssl_cert: Optional[os.PathLike[str] | str] = None,
    ssl_key: Optional[os.PathLike[str] | str] = None,
) -> ThreadingHTTPServer:
    import config
    from web.web_tls import wrap_http_server_tls

    resolved_host = config.get_host(host)
    if port == 0 and not isinstance(port, bool):
        resolved_port = 0
    else:
        resolved_port = config.get_port("web", override=port)

    if engine == "sqlite":
        from web.sqlite_server import create_sqlite_server
        return create_sqlite_server(
            resolved_host,
            resolved_port,
            root=root,
            data_dir=data_dir,
            schema_dir=schema_dir,
            workspace_dir=workspace_dir,
            runtime=runtime,
            scene=scene,
            strict_root=strict_root,
            ssl_cert=ssl_cert,
            ssl_key=ssl_key,
        )
    if engine != "file_mapped":
        raise ValueError("engine must be file_mapped or sqlite")
    if data_dir is None and (workspace_dir is not None or runtime is not None or scene is not None or strict_root):
        effective_root, _ = config.resolve_workspace_root(
            workspace=workspace_dir,
            runtime=runtime,
            scene=scene,
            root=root,
        )
        data_dir = effective_root
    app = RTDBWebApp(root, data_dir=data_dir, schema_dir=schema_dir)
    try:
        server = FileMappedHTTPServer((resolved_host, resolved_port), RequestHandler)
        wrap_http_server_tls(server, ssl_cert, ssl_key)
    except BaseException:
        app.db.close()
        raise
    server.rtdb_app = app  # type: ignore[attr-defined]
    return server


def main(argv: Optional[list[str]] = None) -> int:
    import config
    from web.web_tls import add_tls_arguments, resolve_cli_tls

    project_root = Path(__file__).resolve().parent.parent
    daemonized, cleaned_argv = maybe_daemonize(
        "rtdb_web",
        module="web.server",
        argv=argv,
        cwd=project_root,
        log_dir=project_root / "logs",
    )
    if daemonized:
        return 0

    parser = argparse.ArgumentParser(description="RTDB table definition and data web service")
    parser.add_argument(
        "--host",
        default=None,
        help="服务监听主机地址（未指定时读取 config.HOST）",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help='服务监听端口（未指定时读取 config.PORTS["web"]）',
    )
    parser.add_argument("--root", type=Path, default=config.PROJECT_ROOT)
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--schema-dir", type=Path)
    config.add_workspace_scene_args(parser)
    parser.add_argument("--engine", choices=("file_mapped", "sqlite"), default="sqlite")
    add_tls_arguments(parser)
    args = parser.parse_args(cleaned_argv)
    tls_paths = resolve_cli_tls(args, project_root=project_root)
    server = create_server(
        args.host,
        args.port,
        root=args.root,
        data_dir=args.data_dir,
        schema_dir=args.schema_dir,
        engine=args.engine,
        workspace_dir=args.workspace_dir,
        runtime=args.runtime,
        scene=args.scene,
        strict_root=(args.engine == "sqlite"),
        ssl_cert=tls_paths[0] if tls_paths else None,
        ssl_key=tls_paths[1] if tls_paths else None,
    )
    server_addr = getattr(server, "server_address", None)
    if isinstance(server_addr, tuple) and len(server_addr) >= 2:
        bind_host, bind_port = server_addr[0], server_addr[1]
    else:
        bind_host = config.get_host(args.host)
        bind_port = 0 if (args.port == 0 and not isinstance(args.port, bool)) else config.get_port("web", override=args.port)
    workspaces = getattr(server, "workspaces", None)
    scheme = "https" if getattr(server, "tls_enabled", False) else "http"
    if workspaces is not None:
        runtime_val = getattr(workspaces, "runtime", "")
        scene_val = getattr(workspaces, "scene", "")
        runtime_hint = f", runtime={runtime_val}" if runtime_val else ""
        scene_hint = f", scene={scene_val}" if scene_val else ""
        print(f"RTDB web service listening on {scheme}://{bind_host}:{bind_port} (workspace={workspaces.root}{runtime_hint}{scene_hint})")
    else:
        print(f"RTDB web service listening on {scheme}://{bind_host}:{bind_port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

