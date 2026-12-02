"""将 docs/rtdb-manual.html 渲染为标准 ISO A4（210mm × 297mm）矢量 PDF（docs/rtdb-manual.pdf）。

优先通过本机 Microsoft Edge / Google Chrome 的 DevTools Protocol (Page.printToPDF)
精确锁定 A4 纸张尺寸（8.27 × 11.69 英寸 / 595 × 842 pt）、开启背景色打印并附加中文页眉与页码；
无任何第三方 Python 依赖，并自动校验输出 PDF 的 MediaBox 尺寸与总页数。
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

DOCS_DIR = Path(__file__).resolve().parent
DEFAULT_HTML = DOCS_DIR / "rtdb-manual.html"
DEFAULT_PDF = DOCS_DIR / "rtdb-manual.pdf"

# 国际标准 ISO 216 A4 尺寸（英寸：210mm / 25.4 ≈ 8.2677，297mm / 25.4 ≈ 11.6929）
A4_WIDTH_IN = 8.27
A4_HEIGHT_IN = 11.69
A4_WIDTH_PT = 595.28
A4_HEIGHT_PT = 841.89


def find_chromium_binary() -> Path | None:
    """查找本机可用的 Edge 或 Chrome 可执行文件。"""
    candidates: list[str | None] = [
        os.environ.get("RTDB_PDF_BROWSER"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        shutil.which("msedge"),
        shutil.which("microsoft-edge"),
        shutil.which("google-chrome"),
        shutil.which("chromium"),
        shutil.which("chromium-browser"),
    ]
    for item in candidates:
        if not item:
            continue
        path = Path(item)
        if path.is_file():
            return path
    return None


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class _SimpleCDP:
    """基于标准库 socket 的极简 CDP WebSocket 客户端，用于精准执行 Page.printToPDF。"""

    def __init__(self, ws_url: str, timeout: float = 60.0) -> None:
        rest = ws_url[5:]
        host_port, path = rest.split("/", 1)
        host, port_s = host_port.split(":", 1)
        self.sock = socket.create_connection((host, int(port_s)), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET /{path} HTTP/1.1\r\n"
            f"Host: {host_port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode("ascii"))
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise RuntimeError("CDP WebSocket 握手断开")
            buf += chunk
        hdr, self._leftover = buf.split(b"\r\n\r\n", 1)
        expected = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
        ).decode("ascii")
        if expected.encode("ascii") not in hdr:
            raise RuntimeError("CDP WebSocket 握手校验失败")
        self._id = 0

    def _recv_exact(self, n: int) -> bytes:
        out = bytearray()
        if self._leftover:
            take = min(n, len(self._leftover))
            out.extend(self._leftover[:take])
            self._leftover = self._leftover[take:]
        while len(out) < n:
            chunk = self.sock.recv(n - len(out))
            if not chunk:
                raise RuntimeError("CDP WebSocket 连接中断")
            out.extend(chunk)
        return bytes(out)

    def _send(self, payload: bytes) -> None:
        mask = os.urandom(4)
        length = len(payload)
        hdr = bytearray([0x81])
        if length < 126:
            hdr.append(0x80 | length)
        elif length < 65536:
            hdr.append(0x80 | 126)
            hdr.extend(struct.pack("!H", length))
        else:
            hdr.append(0x80 | 127)
            hdr.extend(struct.pack("!Q", length))
        hdr.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(hdr) + masked)

    def _recv_msg(self) -> dict:
        chunks = []
        while True:
            b1, b2 = self._recv_exact(2)
            fin = (b1 & 0x80) != 0
            opcode = b1 & 0x0F
            masked = (b2 & 0x80) != 0
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._recv_exact(8))[0]
            mask = self._recv_exact(4) if masked else b""
            data = self._recv_exact(length)
            if masked:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            if opcode == 0x08:
                raise RuntimeError("CDP WebSocket 已关闭")
            if opcode in (0x09, 0x0A):
                continue
            chunks.append(data)
            if fin:
                return json.loads(b"".join(chunks).decode("utf-8"))

    def call(self, method: str, params: dict | None = None) -> dict:
        self._id += 1
        req_id = self._id
        self._send(json.dumps({"id": req_id, "method": method, "params": params or {}}).encode("utf-8"))
        while True:
            msg = self._recv_msg()
            if msg.get("id") == req_id:
                if "error" in msg:
                    raise RuntimeError(f"CDP {method} 失败: {msg['error']}")
                return msg.get("result", {})

    def close(self) -> None:
        try:
            self.sock.close()
        except Exception:
            pass


def inspect_pdf_a4(pdf_path: Path) -> tuple[int, tuple[float, float]]:
    """校验 PDF 页数与首页 MediaBox 是否符合 ISO A4（595 × 842 pt）。"""
    data = pdf_path.read_bytes()
    if not data.startswith(b"%PDF-"):
        raise RuntimeError("PDF 文件头无效")
    pages = len(re.findall(rb"/Type\s*/Page\b", data))
    boxes = re.findall(rb"/MediaBox\s*\[\s*([0-9.\-]+)\s+([0-9.\-]+)\s+([0-9.\-]+)\s+([0-9.\-]+)\s*\]", data)
    if not boxes:
        raise RuntimeError("未在 PDF 中解析到 MediaBox 尺寸")
    x0, y0, x1, y1 = (float(v) for v in boxes[0])
    w, h = abs(x1 - x0), abs(y1 - y0)
    if abs(w - A4_WIDTH_PT) > 3.0 or abs(h - A4_HEIGHT_PT) > 3.0:
        raise RuntimeError(f"PDF 页面尺寸不是标准 A4: {w:.2f} × {h:.2f} pt")
    return pages, (w, h)


def _render_via_cdp(browser: Path, html_path: Path, tmp_pdf: Path, timeout: int) -> None:
    port = _pick_free_port()
    profile = Path(tempfile.mkdtemp(prefix="rtdb-a4-pdf-"))
    proc = subprocess.Popen(
        [
            str(browser),
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            "--allow-file-access-from-files",
            f"--remote-debugging-port={port}",
            f"--user-data-dir={profile}",
            "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    cdp = None
    try:
        ws_url = None
        for _ in range(50):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=2) as resp:
                    for item in json.loads(resp.read().decode("utf-8")):
                        if item.get("type") == "page" and item.get("webSocketDebuggerUrl"):
                            ws_url = item["webSocketDebuggerUrl"]
                            break
                if ws_url:
                    break
            except Exception:
                time.sleep(0.15)
        if not ws_url:
            raise RuntimeError("无法连接无头浏览器 CDP 端口")

        cdp = _SimpleCDP(ws_url, timeout=float(timeout))
        cdp.call("Page.enable")
        cdp.call("Runtime.enable")
        cdp.call("Page.navigate", {"url": html_path.as_uri()})

        # 等待文档与全部内联图片解码完成
        deadline = time.time() + min(timeout, 30)
        while time.time() < deadline:
            ready = cdp.call(
                "Runtime.evaluate",
                {
                    "expression": "document.readyState === 'complete' && [...document.images].every(i => i.complete && i.naturalWidth > 0)",
                    "returnByValue": True,
                },
            ).get("result", {}).get("value")
            if ready:
                break
            time.sleep(0.2)
        time.sleep(0.25)

        header_html = (
            '<div style="width:100%;font-size:8px;color:#64748b;'
            'font-family:\'Microsoft YaHei UI\',\'PingFang SC\',sans-serif;'
            'padding:0 14mm;display:flex;justify-content:space-between;align-items:center;'
            'border-bottom:0.5px solid #e2e8f0;padding-bottom:3px;">'
            '<span>RTDB 实时数据库与 Web 管理终端 · 软件说明书</span>'
            '<span>A4 标准打印版</span>'
            '</div>'
        )
        footer_html = (
            '<div style="width:100%;font-size:8px;color:#64748b;'
            'font-family:\'Microsoft YaHei UI\',\'PingFang SC\',sans-serif;'
            'padding:0 14mm;display:flex;justify-content:space-between;align-items:center;'
            'border-top:0.5px solid #e2e8f0;padding-top:3px;">'
            '<span>RTDB User Manual</span>'
            '<span>第 <span class="pageNumber"></span> 页 / 共 <span class="totalPages"></span> 页</span>'
            '</div>'
        )
        res = cdp.call(
            "Page.printToPDF",
            {
                "landscape": False,
                "displayHeaderFooter": True,
                "printBackground": True,
                "scale": 1.0,
                "paperWidth": A4_WIDTH_IN,
                "paperHeight": A4_HEIGHT_IN,
                "marginTop": 0.64,
                "marginBottom": 0.64,
                "marginLeft": 0.55,
                "marginRight": 0.55,
                "headerTemplate": header_html,
                "footerTemplate": footer_html,
                "preferCSSPageSize": True,
            },
        )
        pdf_bytes = base64.b64decode(res["data"])
        tmp_pdf.write_bytes(pdf_bytes)
    finally:
        if cdp is not None:
            cdp.close()
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
        shutil.rmtree(profile, ignore_errors=True)


def build_manual_pdf(
    html_path: Path = DEFAULT_HTML,
    pdf_path: Path = DEFAULT_PDF,
    *,
    timeout: int = 90,
) -> Path:
    """使用 Chromium Headless 将 HTML 说明书导出为标准 A4 矢量 PDF（带中文页眉与页码）。"""
    html_path = Path(html_path).resolve()
    pdf_path = Path(pdf_path).resolve()
    if not html_path.is_file():
        raise FileNotFoundError(f"未找到说明书 HTML 源文件: {html_path}")

    browser = find_chromium_binary()
    if browser is None:
        raise RuntimeError("未在本机找到 Microsoft Edge 或 Google Chrome，无法生成 PDF")

    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_pdf = pdf_path.with_suffix(".pdf.tmp")
    tmp_pdf.unlink(missing_ok=True)

    _render_via_cdp(browser, html_path, tmp_pdf, timeout=timeout)
    if not tmp_pdf.is_file() or tmp_pdf.stat().st_size < 1024:
        tmp_pdf.unlink(missing_ok=True)
        raise RuntimeError("生成 A4 PDF 失败，输出文件为空")

    inspect_pdf_a4(tmp_pdf)
    os.replace(tmp_pdf, pdf_path)
    return pdf_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成标准 A4 版 RTDB 软件说明书 PDF")
    parser.add_argument("--html", type=Path, default=DEFAULT_HTML, help="输入 HTML 路径")
    parser.add_argument("--output", type=Path, default=DEFAULT_PDF, help="输出 PDF 路径")
    args = parser.parse_args(argv)
    output = build_manual_pdf(args.html, args.output)
    pages, (w, h) = inspect_pdf_a4(output)
    print(f"已生成标准 A4 说明书 PDF: {output} ({output.stat().st_size:,} 字节，共 {pages} 页，尺寸 {w:.1f}×{h:.1f} pt)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
