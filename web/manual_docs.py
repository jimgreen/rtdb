"""RTDB 软件说明书在线访问与 HTML / PDF 附件下载公共辅助模块。"""
from __future__ import annotations

import gzip
from pathlib import Path
from urllib.parse import quote

from .errors import APIError

REPO_ROOT = Path(__file__).resolve().parents[1]
DOCS_ROOT = REPO_ROOT / "docs"
MANUAL_HTML_PATH = DOCS_ROOT / "rtdb-manual.html"
MANUAL_PDF_PATH = DOCS_ROOT / "rtdb-manual.pdf"


def _ensure_pdf_ready() -> Path:
    """确保 PDF 说明书存在；如缺失且本机支持无头浏览器则按需生成。"""
    if MANUAL_PDF_PATH.is_file() and MANUAL_PDF_PATH.stat().st_size >= 1024:
        return MANUAL_PDF_PATH
    if not MANUAL_HTML_PATH.is_file():
        raise APIError(404, "软件说明书 HTML 源文件不存在")
    try:
        from docs.build_manual_pdf import build_manual_pdf
        return build_manual_pdf(MANUAL_HTML_PATH, MANUAL_PDF_PATH)
    except Exception as exc:
        raise APIError(503, f"PDF 说明书尚未就绪：{exc}") from exc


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
    """向 BaseHTTPRequestHandler 写入软件说明书响应（支持 ETag、gzip 与中文附件名）。"""
    target, media, ascii_name, utf8_name = resolve_manual_file(fmt)
    stat_info = target.stat()
    etag = f'"{stat_info.st_mtime_ns:x}-{stat_info.st_size:x}-{1 if download else 0}"'
    if_none_match = handler.headers.get("If-None-Match", "")
    if etag in [part.strip() for part in if_none_match.split(",")]:
        handler.send_response(304)
        handler.send_header("ETag", etag)
        handler.send_header("Cache-Control", "no-cache")
        handler.send_header("X-Content-Type-Options", "nosniff")
        handler.end_headers()
        return

    raw_body = target.read_bytes()
    accepts_gzip = "gzip" in handler.headers.get("Accept-Encoding", "").lower()
    # PDF 本身已高度压缩，仅对 HTML 启用 gzip
    if media.startswith("text/") and len(raw_body) >= 1024 and accepts_gzip:
        body = gzip.compress(raw_body, compresslevel=5)
        compressed = True
    else:
        body = raw_body
        compressed = False

    handler.send_response(200)
    handler.send_header("Content-Type", media)
    if download:
        disposition = f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(utf8_name)}"
        handler.send_header("Content-Disposition", disposition)
    if compressed:
        handler.send_header("Content-Encoding", "gzip")
        handler.send_header("Vary", "Accept-Encoding")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("ETag", etag)
    handler.send_header("Cache-Control", "no-cache")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.end_headers()
    handler.wfile.write(body)
