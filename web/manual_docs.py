"""RTDB 软件说明书在线访问与 HTML / PDF 附件下载公共辅助模块。"""
from __future__ import annotations

import gzip
import threading
from pathlib import Path
from urllib.parse import quote

from .errors import APIError

REPO_ROOT = Path(__file__).resolve().parents[1]
DOCS_ROOT = REPO_ROOT / "docs"
MANUAL_HTML_PATH = DOCS_ROOT / "rtdb-manual.html"
MANUAL_PDF_PATH = DOCS_ROOT / "rtdb-manual.pdf"

_STREAM_CHUNK_BYTES = 128 * 1024
_PDF_BUILD_LOCK = threading.Lock()
_HTML_GZIP_LOCK = threading.Lock()
# 仅缓存单份预压缩 HTML（按 path/mtime_ns/size 自动失效），避免反复读盘与 gzip 压缩。
_HTML_GZIP_CACHE: tuple[tuple[str, int, int], bytes] | None = None


def _ensure_pdf_ready() -> Path:
    """确保 PDF 说明书存在；如缺失且本机支持无头浏览器则按需生成（进程内互斥防踩踏）。"""
    if MANUAL_PDF_PATH.is_file() and MANUAL_PDF_PATH.stat().st_size >= 1024:
        return MANUAL_PDF_PATH
    with _PDF_BUILD_LOCK:
        if MANUAL_PDF_PATH.is_file() and MANUAL_PDF_PATH.stat().st_size >= 1024:
            return MANUAL_PDF_PATH
        if not MANUAL_HTML_PATH.is_file():
            raise APIError(404, "软件说明书 HTML 源文件不存在")
        try:
            from docs.build_manual_pdf import build_manual_pdf
            return build_manual_pdf(MANUAL_HTML_PATH, MANUAL_PDF_PATH)
        except Exception as exc:
            raise APIError(503, f"PDF 说明书尚未就绪：{exc}") from exc


def _get_gzipped_html(target: Path, fingerprint: tuple[str, int, int]) -> bytes:
    """按 (path, mtime_ns, size) 读取或重建单份 HTML 预压缩缓存。"""
    global _HTML_GZIP_CACHE
    with _HTML_GZIP_LOCK:
        if _HTML_GZIP_CACHE is not None and _HTML_GZIP_CACHE[0] == fingerprint:
            return _HTML_GZIP_CACHE[1]
    compressed = gzip.compress(target.read_bytes(), compresslevel=5)
    with _HTML_GZIP_LOCK:
        _HTML_GZIP_CACHE = (fingerprint, compressed)
    return compressed


def resolve_manual_file(fmt: str) -> tuple[Path, str, str, str]:
    """根据格式解析说明书路径、MIME、ASCII 回退文件名与 UTF-8 中文下载文件名。"""
    normalized = (fmt or "html").strip().lower()
    if normalized == "html":
        if not MANUAL_HTML_PATH.is_file():
            raise APIError(404, "软件说明书不存在")
        return (
            MANUAL_HTML_PATH,
            "text/html; charset=utf-8",
            "rtdb-manual.html",
            "RTDB软件说明书.html",
        )
    if normalized == "pdf":
        pdf_path = _ensure_pdf_ready()
        return (
            pdf_path,
            "application/pdf",
            "rtdb-manual.pdf",
            "RTDB软件说明书.pdf",
        )
    raise APIError(400, "不支持的说明书下载格式，仅支持 html 或 pdf")


def serve_manual_response(handler, *, fmt: str = "html", download: bool = False) -> None:
    """向 BaseHTTPRequestHandler 写入软件说明书响应（支持 ETag、HTML 预压缩缓存与 128KB 流式分块发送）。"""
    target, media, ascii_name, utf8_name = resolve_manual_file(fmt)
    stat_info = target.stat()
    etag = f'"{stat_info.st_mtime_ns:x}-{stat_info.st_size:x}-{1 if download else 0}"'
    if_none_match = handler.headers.get("If-None-Match", "")
    if etag in [part.strip() for part in if_none_match.split(",")]:
        try:
            handler.send_response(304)
            handler.send_header("ETag", etag)
            handler.send_header("Cache-Control", "no-cache")
            handler.send_header("X-Content-Type-Options", "nosniff")
            handler.end_headers()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            handler.close_connection = True
        return

    accepts_gzip = "gzip" in handler.headers.get("Accept-Encoding", "").lower()
    # PDF 本身已高度压缩，仅对 HTML 启用预压缩缓存
    use_gzip = media.startswith("text/") and stat_info.st_size >= 1024 and accepts_gzip
    gzip_body: bytes | None = None
    if use_gzip:
        fingerprint = (str(target.resolve()), stat_info.st_mtime_ns, stat_info.st_size)
        gzip_body = _get_gzipped_html(target, fingerprint)
        content_length = len(gzip_body)
    else:
        content_length = stat_info.st_size

    try:
        handler.send_response(200)
        handler.send_header("Content-Type", media)
        if download:
            disposition = f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(utf8_name)}"
            handler.send_header("Content-Disposition", disposition)
        if use_gzip:
            handler.send_header("Content-Encoding", "gzip")
            handler.send_header("Vary", "Accept-Encoding")
        handler.send_header("Content-Length", str(content_length))
        handler.send_header("ETag", etag)
        handler.send_header("Cache-Control", "no-cache")
        handler.send_header("X-Content-Type-Options", "nosniff")
        handler.end_headers()
        if gzip_body is not None:
            handler.wfile.write(gzip_body)
        else:
            remaining = content_length
            with target.open("rb") as stream:
                while remaining > 0:
                    chunk = stream.read(min(_STREAM_CHUNK_BYTES, remaining))
                    if not chunk:
                        break
                    handler.wfile.write(chunk)
                    remaining -= len(chunk)
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
        handler.close_connection = True
