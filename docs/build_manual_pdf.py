"""将 docs/rtdb-manual.html 渲染为高清晰度 A4 矢量 PDF（docs/rtdb-manual.pdf）。

优先使用本机已安装的 Microsoft Edge 或 Google Chrome 无头模式进行排版渲染，
无任何第三方 Python 依赖，完整保留中文矢量字体、SVG 架构图与分页样式。
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

DOCS_DIR = Path(__file__).resolve().parent
DEFAULT_HTML = DOCS_DIR / "rtdb-manual.html"
DEFAULT_PDF = DOCS_DIR / "rtdb-manual.pdf"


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


def build_manual_pdf(
    html_path: Path = DEFAULT_HTML,
    pdf_path: Path = DEFAULT_PDF,
    *,
    timeout: int = 60,
) -> Path:
    """使用 Chromium Headless 将 HTML 说明书导出为 PDF。"""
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

    cmd = [
        str(browser),
        "--headless=new",
        "--disable-gpu",
        "--no-first-run",
        "--no-default-browser-check",
        "--allow-file-access-from-files",
        "--no-pdf-header-footer",
        f"--print-to-pdf={tmp_pdf}",
        html_path.as_uri(),
    ]
    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if result.returncode != 0 or not tmp_pdf.is_file() or tmp_pdf.stat().st_size < 1024:
        tmp_pdf.unlink(missing_ok=True)
        detail = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(f"生成 PDF 失败 (exit={result.returncode}): {detail}")

    header = tmp_pdf.read_bytes()[:5]
    if header != b"%PDF-":
        tmp_pdf.unlink(missing_ok=True)
        raise RuntimeError("生成的 PDF 文件头校验失败")

    os.replace(tmp_pdf, pdf_path)
    return pdf_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成 RTDB 软件说明书 PDF")
    parser.add_argument("--html", type=Path, default=DEFAULT_HTML, help="输入 HTML 路径")
    parser.add_argument("--output", type=Path, default=DEFAULT_PDF, help="输出 PDF 路径")
    args = parser.parse_args(argv)
    output = build_manual_pdf(args.html, args.output)
    print(f"已生成软件说明书 PDF: {output} ({output.stat().st_size:,} 字节)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
