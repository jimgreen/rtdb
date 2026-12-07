"""RTDB Web 服务（web.sqlite_server / web.server）后台脱离运行回归测试。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.request import urlopen

from web import mcp_server, server as web_server, sqlite_server, web_daemon

ROOT = Path(__file__).resolve().parents[1]


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _terminate_pid(pid: int) -> None:
    if pid <= 0:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    else:
        try:
            os.kill(pid, 15)
        except ProcessLookupError:
            return
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        if os.name == "nt":
            probe = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                check=False,
            )
            if str(pid) not in (probe.stdout or ""):
                return
        else:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
        time.sleep(0.1)


def _wait_health(port: int, timeout: float = 10.0) -> dict:
    deadline = time.monotonic() + timeout
    last_err: Exception | None = None
    url = f"http://127.0.0.1:{port}/api/health"
    while time.monotonic() < deadline:
        try:
            with urlopen(url, timeout=2.0) as resp:
                if resp.status == 200:
                    return json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            last_err = exc
            time.sleep(0.15)
    raise AssertionError(f"等待 {url} 就绪超时: {last_err}")


class RtdbWebDaemonTests(unittest.TestCase):
    def test_start_ps1_exists_and_supports_foreground(self):
        script = ROOT / "start.ps1"
        self.assertTrue(script.is_file())
        text = script.read_text(encoding="utf-8")
        self.assertIn("web.sqlite_server", text)
        self.assertIn("--daemon", text)
        self.assertIn("-Foreground", text)
        self.assertIn("--foreground", text)

    def test_mcp_server_stdio_is_untouched(self):
        # 确认 web/mcp_server.py 未被接入后台脱离逻辑，保持 stdio 语义纯净
        src = Path(mcp_server.__file__).read_text(encoding="utf-8")
        self.assertNotIn("maybe_daemonize", src)

    def test_sqlite_and_web_server_daemon_mode(self):
        with tempfile.TemporaryDirectory(prefix="rtdb-daemon-test-") as tmp_dir:
            ws = Path(tmp_dir)
            (ws / "realtime" / "qinling").mkdir(parents=True, exist_ok=True)
            cases = (
                (
                    "web.sqlite_server",
                    [
                        "--daemon",
                        "--host", "127.0.0.1",
                        "--workspace", str(ws),
                        "--runtime", "realtime",
                        "--scene", "qinling",
                    ],
                ),
                (
                    "web.server",
                    [
                        "--daemon",
                        "--host", "127.0.0.1",
                        "--engine", "sqlite",
                        "--workspace", str(ws),
                        "--runtime", "realtime",
                        "--scene", "qinling",
                    ],
                ),
            )
            for module_name, extra_args in cases:
                with self.subTest(module=module_name):
                    port = _pick_free_port()
                    env = dict(os.environ)
                    env.pop("PYTEST_CURRENT_TEST", None)
                    env.pop("SCADA_FOREGROUND", None)
                    env.pop("_SCADA_WEB_DAEMON_CHILD", None)
                    cmd = [
                        sys.executable,
                        "-X", "utf8",
                        "-B",
                        "-m", module_name,
                        "--port", str(port),
                        *extra_args,
                    ]
                    daemon_pid = 0
                    try:
                        res = subprocess.run(
                            cmd,
                            cwd=str(ROOT),
                            env=env,
                            stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE,
                            text=True,
                            encoding="utf-8",
                            errors="replace",
                            timeout=20,
                            check=False,
                        )
                        self.assertEqual(
                            res.returncode,
                            0,
                            f"{module_name} 退出码异常: stdout={res.stdout!r}, stderr={res.stderr!r}",
                        )
                        match = re.search(r"PID=(\d+)", res.stdout or "")
                        self.assertIsNotNone(match, f"未在输出中发现后台 PID: {res.stdout!r}")
                        daemon_pid = int(match.group(1))
                        payload = _wait_health(port, timeout=10.0)
                        self.assertTrue(payload.get("ok") or payload.get("status") == "ok", payload)
                    finally:
                        if daemon_pid:
                            _terminate_pid(daemon_pid)

    def test_foreground_stays_in_process(self):
        self.assertEqual(web_daemon.strip_daemon_flags(["--foreground", "--port", "0"]), (["--port", "0"], False, True))
        with patch.object(sqlite_server, "create_sqlite_server") as fake_sql:
            srv = fake_sql.return_value
            srv.server_address = ("127.0.0.1", 18878)
            srv.workspaces.root = Path(".")
            srv.workspaces.runtime = ""
            srv.workspaces.scene = ""
            srv.tls_enabled = False
            srv.serve_forever.side_effect = KeyboardInterrupt()
            rc = sqlite_server.main(["--foreground", "--host", "127.0.0.1", "--port", "0"])
            self.assertEqual(rc, 0)
            fake_sql.assert_called_once()
        with patch.object(web_server, "create_server") as fake_web:
            srv = fake_web.return_value
            srv.server_address = ("127.0.0.1", 18877)
            srv.workspaces = None
            srv.tls_enabled = False
            srv.serve_forever.side_effect = KeyboardInterrupt()
            rc = web_server.main(["--foreground", "--host", "127.0.0.1", "--port", "0"])
            self.assertEqual(rc, 0)
            fake_web.assert_called_once()


if __name__ == "__main__":
    unittest.main()
