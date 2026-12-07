"""RTDB 统一工作区文件导出 API 单元测试。"""
from __future__ import annotations

import base64
from contextlib import closing
import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest

from web.sqlite_server import create_sqlite_server


def request(server, path, *, method="GET", body=None):
    with closing(http.client.HTTPConnection(*server.server_address, timeout=10)) as conn:
        payload = json.dumps(body) if body is not None else None
        headers = {"Content-Type": "application/json"} if body is not None else {}
        conn.request(method, path, payload, headers)
        resp = conn.getresponse()
        raw = resp.read()
        ctype = resp.getheader("Content-Type", "")
        if ctype.startswith("application/json"):
            return resp.status, json.loads(raw.decode("utf-8"))
        return resp.status, raw.decode("utf-8", errors="replace")


class RTDBWebExportTests(unittest.TestCase):
    def test_dirs_mkdir_save_overwrite_and_security(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            server = create_sqlite_server("127.0.0.1", 0, workspace_dir=str(root), strict_root=True)
            worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
            worker.start()
            try:
                for asset in ("/static/file-export.js", "/static/file-export.css"):
                    st, text = request(server, asset)
                    self.assertEqual(st, 200, asset)
                    self.assertTrue(len(text) > 100)

                st, listing = request(server, "/api/export/dirs")
                self.assertEqual(st, 200, listing)
                self.assertEqual(listing["dir"], "")

                st, mk = request(server, "/api/export/mkdir", method="POST", body={"dir": "", "name": "exports"})
                self.assertEqual(st, 201, mk)
                self.assertEqual(mk["dir"], "exports")

                st, saved = request(
                    server,
                    "/api/export/save",
                    method="POST",
                    body={"dir": "exports/rtdb", "filename": "table.csv", "content": "id,val\n1,2\n"},
                )
                self.assertEqual(st, 200, saved)
                target = root / "exports" / "rtdb" / "table.csv"
                self.assertEqual(target.read_text(encoding="utf-8"), "id,val\n1,2\n")

                st, conflict = request(
                    server,
                    "/api/export/save",
                    method="POST",
                    body={"dir": "exports/rtdb", "filename": "table.csv", "content": "v2"},
                )
                self.assertEqual(st, 409, conflict)
                self.assertEqual(conflict["error"]["code"], "file_exists")

                st, overwritten = request(
                    server,
                    "/api/export/save",
                    method="POST",
                    body={"dir": "exports/rtdb", "filename": "table.csv", "content": "v2", "overwrite": True},
                )
                self.assertEqual(st, 200, overwritten)
                self.assertEqual(target.read_text(encoding="utf-8"), "v2")

                raw_png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
                st, bin_saved = request(
                    server,
                    "/api/export/save",
                    method="POST",
                    body={
                        "dir": "exports",
                        "filename": "trend.png",
                        "content": base64.b64encode(raw_png).decode("ascii"),
                        "encoding": "base64",
                    },
                )
                self.assertEqual(st, 200, bin_saved)
                self.assertEqual((root / "exports" / "trend.png").read_bytes(), raw_png)

                for bad_body in (
                    {"dir": "../outside", "filename": "a.csv", "content": "x"},
                    {"dir": "C:/temp", "filename": "a.csv", "content": "x"},
                    {"dir": ".git", "filename": "a.csv", "content": "x"},
                    {"dir": "exports", "filename": "demo.db", "content": "x"},
                ):
                    st, err = request(server, "/api/export/save", method="POST", body=bad_body)
                    self.assertEqual(st, 400, msg=f"应拦截非法请求 {bad_body}，实际 {st} {err}")
            finally:
                server.shutdown()
                worker.join(timeout=5)
                server.server_close()


if __name__ == "__main__":
    unittest.main()
