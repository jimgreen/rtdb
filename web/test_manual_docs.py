"""测试 RTDB 软件说明书的在线阅读及 HTML / PDF 下载路由（覆盖 SQLite 主服务与 File-Mapped 服务）。"""
from __future__ import annotations

import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from web.server import create_server
from web.sqlite_server import create_sqlite_server


class ManualDocsRouteTests(unittest.TestCase):
    def _run_suite_for_server(self, server) -> None:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        host, port = server.server_address
        base = f"http://{host}:{port}"
        try:
            # 1) 首页应挂接 /manual 入口链接
            with urllib.request.urlopen(f"{base}/", timeout=10) as resp:
                self.assertEqual(resp.status, 200)
                home_html = resp.read().decode("utf-8")
                self.assertIn('href="/manual"', home_html)

            # 2) 在线浏览 /manual 与 /docs/manual
            for route in ("/manual", "/docs/manual"):
                with urllib.request.urlopen(f"{base}{route}", timeout=10) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertIn("text/html", resp.headers.get("Content-Type", ""))
                    self.assertIsNone(resp.headers.get("Content-Disposition"))
                    body = resp.read().decode("utf-8")
                    self.assertIn("RTDB 实时数据库与 Web 管理终端", body)
                    self.assertIn("A4 标准打印版", body)
                    self.assertIn("项目背景、设计目的与产品特征", body)
                    self.assertIn("项目总结", body)
                    self.assertNotIn("{{IMG:", body)
                    self.assertGreaterEqual(body.count("data:image/jpeg;base64,"), 30)

            # 3) 下载离线自包含 HTML
            with urllib.request.urlopen(f"{base}/manual/download?format=html", timeout=10) as resp:
                self.assertEqual(resp.status, 200)
                self.assertIn("text/html", resp.headers.get("Content-Type", ""))
                disp = resp.headers.get("Content-Disposition", "")
                self.assertIn("attachment", disp)
                self.assertIn("rtdb-manual.html", disp)
                etag = resp.headers.get("ETag")
                self.assertTrue(etag)
                html_bytes = resp.read()
                self.assertGreater(len(html_bytes), 100_000)

            # 4) 验证 ETag 304 协商缓存
            req304 = urllib.request.Request(
                f"{base}/manual/download?format=html",
                headers={"If-None-Match": etag},
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx304:
                urllib.request.urlopen(req304, timeout=10)
            self.assertEqual(ctx304.exception.code, 304)

            # 5) 下载 A4 矢量 PDF
            with urllib.request.urlopen(f"{base}/manual/download?format=pdf", timeout=15) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.headers.get("Content-Type"), "application/pdf")
                disp = resp.headers.get("Content-Disposition", "")
                self.assertIn("attachment", disp)
                self.assertIn("rtdb-manual.pdf", disp)
                pdf_bytes = resp.read()
                self.assertTrue(pdf_bytes.startswith(b"%PDF-"))
                self.assertGreater(len(pdf_bytes), 100_000)
                # 校验 PDF 尺寸符合标准 ISO A4（595.28 × 841.89 pt）
                import re
                boxes = re.findall(rb"/MediaBox\s*\[\s*([0-9.\-]+)\s+([0-9.\-]+)\s+([0-9.\-]+)\s+([0-9.\-]+)\s*\]", pdf_bytes)
                self.assertTrue(boxes, "PDF 缺少 MediaBox")
                x0, y0, x1, y1 = (float(v) for v in boxes[0])
                self.assertAlmostEqual(abs(x1 - x0), 595.28, delta=3.0)
                self.assertAlmostEqual(abs(y1 - y0), 841.89, delta=3.0)

            # 6) 非法格式返回 400
            with self.assertRaises(urllib.error.HTTPError) as ctx400:
                urllib.request.urlopen(f"{base}/manual/download?format=docx", timeout=10)
            self.assertEqual(ctx400.exception.code, 400)
        finally:
            server.shutdown()
            server.server_close()

    def test_sqlite_server_manual_routes(self) -> None:
        with tempfile.TemporaryDirectory(prefix="rtdb-manual-sqlite-") as tmp:
            server = create_sqlite_server("127.0.0.1", 0, workspace_dir=Path(tmp))
            self._run_suite_for_server(server)

    def test_file_mapped_server_manual_routes(self) -> None:
        with tempfile.TemporaryDirectory(prefix="rtdb-manual-fm-") as tmp:
            root = Path(tmp)
            server = create_server(
                "127.0.0.1",
                0,
                root=root,
                data_dir=root / "dat",
                schema_dir=root / "schema",
                engine="file_mapped",
            )
            self._run_suite_for_server(server)


if __name__ == "__main__":
    unittest.main()
