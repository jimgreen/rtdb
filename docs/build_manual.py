"""编译 RTDB 软件说明书：将模板与高清实景截图内联打包为单文件离线 HTML，并渲染 A4 矢量 PDF。

用法：
    python docs/build_manual.py
"""
from __future__ import annotations

import base64
import mimetypes
import re
import sys
from pathlib import Path

DOCS_DIR = Path(__file__).resolve().parent
if str(DOCS_DIR) not in sys.path:
    sys.path.insert(0, str(DOCS_DIR))

from build_manual_pdf import build_manual_pdf, inspect_pdf_a4

TEMPLATE_PATH = DOCS_DIR / "manual_template.html"
ASSETS_DIR = DOCS_DIR / "assets"
OUTPUT_HTML = DOCS_DIR / "rtdb-manual.html"
OUTPUT_PDF = DOCS_DIR / "rtdb-manual.pdf"

IMG_TOKEN_RE = re.compile(r"\{\{IMG:([A-Za-z0-9_.-]+)\}\}")


def build_manual_html(
    template_path: Path = TEMPLATE_PATH,
    assets_dir: Path = ASSETS_DIR,
    output_html: Path = OUTPUT_HTML,
) -> tuple[Path, int]:
    """将模板中所有 {{IMG:...}} 替换为 Base64 Data URI，输出完全自包含的离线 HTML。"""
    template = template_path.read_text(encoding="utf-8")
    embedded = 0

    def replacer(match: re.Match[str]) -> str:
        nonlocal embedded
        filename = match.group(1)
        img_path = (assets_dir / filename).resolve()
        if assets_dir.resolve() not in img_path.parents or not img_path.is_file():
            raise FileNotFoundError(f"说明书引用的截图不存在: {img_path}")
        mime = mimetypes.guess_type(img_path.name)[0] or "image/jpeg"
        b64 = base64.b64encode(img_path.read_bytes()).decode("ascii")
        embedded += 1
        return f"data:{mime};base64,{b64}"

    rendered = IMG_TOKEN_RE.sub(replacer, template)
    if "{{" in rendered and "IMG:" in rendered:
        raise RuntimeError("存在未替换的图片占位符")
    output_html.write_text(rendered, encoding="utf-8")
    return output_html, embedded


def main() -> int:
    html_path, img_count = build_manual_html()
    print(f"已编译离线单文件 HTML: {html_path} ({html_path.stat().st_size:,} 字节，内联 {img_count} 张实景截图)")
    pdf_path = build_manual_pdf(html_path, OUTPUT_PDF, timeout=90)
    pages, (w, h) = inspect_pdf_a4(pdf_path)
    print(f"已渲染标准 A4 矢量 PDF: {pdf_path} ({pdf_path.stat().st_size:,} 字节，共 {pages} 页，尺寸 {w:.1f}×{h:.1f} pt)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
