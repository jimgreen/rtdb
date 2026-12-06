"""使用本机 Edge/Chrome DevTools Protocol (CDP) 无头采集 RTDB Web 实景操作截图。

纯 Python 标准库实现，零第三方依赖；仅执行只读 UI 交互与视口截图，不写入任何业务数据库。
输出截图至 docs/assets/*.jpg，供 docs/build_manual.py 内联编入离线 HTML 与 PDF 说明书。
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

DOCS_DIR = Path(__file__).resolve().parent
REPO_ROOT = DOCS_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import config
from build_manual_pdf import find_chromium_binary

ASSETS_DIR = DOCS_DIR / "assets"
BASE_URL = f"http://{config.get_host()}:{config.get_port('sqlite')}"
DEFAULT_WORKSPACE = "realtime/qinling/sqldb/agc"
DEFAULT_DATABASE = "agc.db"


class MinimalCDPClient:
    """基于 Python 标准库 socket 的最小化 RFC6455 WebSocket + CDP 客户端。"""

    def __init__(self, ws_url: str, timeout: float = 20.0) -> None:
        assert ws_url.startswith("ws://")
        rest = ws_url[5:]
        host_port, path = rest.split("/", 1)
        path = "/" + path
        host, port_str = host_port.split(":", 1)
        self.sock = socket.create_connection((host, int(port_str)), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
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
                raise RuntimeError("WebSocket 握手意外断开")
            buf += chunk
        header_block, self._leftover = buf.split(b"\r\n\r\n", 1)
        expected = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
        ).decode("ascii")
        if expected.encode("ascii") not in header_block:
            raise RuntimeError(f"WebSocket 握手校验失败: {header_block!r}")
        self._msg_id = 0

    def _recv_exact(self, n: int) -> bytes:
        out = bytearray()
        if self._leftover:
            take = min(n, len(self._leftover))
            out.extend(self._leftover[:take])
            self._leftover = self._leftover[take:]
        while len(out) < n:
            chunk = self.sock.recv(n - len(out))
            if not chunk:
                raise RuntimeError("WebSocket 连接中断")
            out.extend(chunk)
        return bytes(out)

    def _send_frame(self, payload: bytes) -> None:
        mask = os.urandom(4)
        length = len(payload)
        header = bytearray([0x81])
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def _recv_message(self) -> str:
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
                raise RuntimeError("WebSocket 被远端关闭")
            if opcode == 0x09:
                # Pong
                continue
            chunks.append(data)
            if fin:
                return b"".join(chunks).decode("utf-8")

    def call(self, method: str, params: dict | None = None) -> dict:
        self._msg_id += 1
        req_id = self._msg_id
        body = json.dumps({"id": req_id, "method": method, "params": params or {}}).encode("utf-8")
        self._send_frame(body)
        while True:
            raw = self._recv_message()
            msg = json.loads(raw)
            if msg.get("id") == req_id:
                if "error" in msg:
                    raise RuntimeError(f"CDP {method} 错误: {msg['error']}")
                return msg.get("result", {})

    def eval_js(self, expr: str):
        res = self.call(
            "Runtime.evaluate",
            {"expression": expr, "awaitPromise": True, "returnByValue": True},
        )
        if "exceptionDetails" in res:
            raise RuntimeError(f"JS 异常: {res['exceptionDetails']}")
        return res.get("result", {}).get("value")

    def screenshot(self, path: Path, fmt: str = "jpeg", quality: int = 88) -> None:
        params = {"format": fmt}
        if fmt == "jpeg":
            params["quality"] = quality
        res = self.call("Page.captureScreenshot", params)
        data = base64.b64decode(res["data"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        print(f"  [SHOT] {path.name} ({len(data):,} 字节)")

    def close(self) -> None:
        try:
            self.sock.close()
        except Exception:
            pass


def wait_for_condition(cdp: MinimalCDPClient, js_expr: str, timeout: float = 12.0, step: float = 0.2) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if cdp.eval_js(js_expr):
            return
        time.sleep(step)
    raise TimeoutError(f"等待条件超时: {js_expr}")


def pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def capture_all() -> None:
    browser = find_chromium_binary()
    if browser is None:
        raise RuntimeError("未找到 Edge 或 Chrome 浏览器")

    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    debug_port = pick_free_port()
    profile_dir = tempfile.mkdtemp(prefix="rtdb-manual-shot-")
    proc = subprocess.Popen(
        [
            str(browser),
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            "--window-size=1360,820",
            f"--remote-debugging-port={debug_port}",
            f"--user-data-dir={profile_dir}",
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
                with urllib.request.urlopen(f"http://127.0.0.1:{debug_port}/json/list", timeout=2) as resp:
                    targets = json.loads(resp.read().decode("utf-8"))
                for t in targets:
                    if t.get("type") == "page" and t.get("webSocketDebuggerUrl"):
                        ws_url = t["webSocketDebuggerUrl"]
                        break
                if ws_url:
                    break
            except Exception:
                time.sleep(0.2)
        if not ws_url:
            raise RuntimeError("未能连接到无头浏览器 CDP 调试端口")

        cdp = MinimalCDPClient(ws_url, timeout=25.0)
        cdp.call("Page.enable")
        cdp.call("Runtime.enable")
        cdp.call(
            "Emulation.setDeviceMetricsOverride",
            {"width": 1360, "height": 820, "deviceScaleFactor": 1.25, "mobile": False},
        )

        # 打开真实 AGC 业务库主界面
        target_url = f"{BASE_URL}/?workspace={DEFAULT_WORKSPACE}&database={DEFAULT_DATABASE}"
        cdp.call("Page.navigate", {"url": target_url})
        wait_for_condition(
            cdp,
            "Boolean(document.querySelector('#table-list .table-entry') && document.querySelector('#data-grid tbody tr'))",
            timeout=15.0,
        )
        time.sleep(0.5)

        # 确保处于干净的云岚清辉浅色默认态，关闭弹窗与临时提示条
        cdp.eval_js(
            """(() => {
              document.querySelectorAll('dialog[open]').forEach(d => d.close('cancel'));
              document.querySelectorAll('.operation-notice button, .notice button').forEach(b => b.click());
              if (document.documentElement.classList.contains('sidebar-collapsed')) {
                document.getElementById('toggle-sidebar')?.click();
              }
              const items = [...document.querySelectorAll('#table-list .table-entry')];
              const curves = items.find(el => (el.textContent || '').includes('agc_device_curves'));
              if (curves) curves.querySelector('button.table-item')?.click();
            })()"""
        )
        time.sleep(0.8)
        wait_for_condition(cdp, "Boolean(document.querySelector('#data-grid tbody tr'))", timeout=10.0)
        cdp.eval_js(
            """(() => {
              document.querySelectorAll('dialog[open]').forEach(d => d.close('cancel'));
              const n = document.getElementById('operation-notice');
              if (n) n.hidden = true;
            })()"""
        )
        time.sleep(0.35)

        # 图 1：主界面全景（结果展示 + 单列双行表索引 + 字段手风琴 + 滑动指示器）
        cdp.screenshot(ASSETS_DIR / "01_main_overview.jpg")

        # 图 2：52px 紧凑图标轨 + 浮出式菜单（Flyout Popover）
        cdp.eval_js(
            """(() => {
              if (!document.documentElement.classList.contains('sidebar-collapsed')) {
                document.getElementById('toggle-sidebar')?.click();
              }
            })()"""
        )
        time.sleep(0.45)
        cdp.eval_js("document.getElementById('rail-tables-btn')?.click()")
        time.sleep(0.35)
        cdp.screenshot(ASSETS_DIR / "02_sidebar_rail_flyout.jpg")
        # 恢复展开侧边栏
        cdp.eval_js(
            """(() => {
              document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
              if (document.documentElement.classList.contains('sidebar-collapsed')) {
                document.getElementById('rail-expand-btn')?.click();
              }
            })()"""
        )
        time.sleep(0.4)

        # 图 3：工作区快速切库下拉菜单
        cdp.eval_js("document.getElementById('current-database-file')?.click()")
        time.sleep(0.45)
        cdp.screenshot(ASSETS_DIR / "03_db_switcher.jpg")
        cdp.eval_js("document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))")
        time.sleep(0.25)

        # 图 4：多行 SQL 抽屉 + 常用收藏 + 快捷筛选 + 右键上下文菜单
        cdp.eval_js(
            """(() => {
              const items = [...document.querySelectorAll('#table-list .table-entry')];
              const strat = items.find(el => (el.textContent || '').includes('agc_strategy_commands'));
              if (strat) strat.querySelector('button.table-item')?.click();
            })()"""
        )
        time.sleep(0.7)
        cdp.eval_js("document.querySelectorAll('dialog[open]').forEach(d => d.close('cancel'))")
        cdp.eval_js(
            """(() => {
              const drawerBtn = document.getElementById('sql-drawer-toggle');
              if (drawerBtn && drawerBtn.getAttribute('aria-expanded') !== 'true') drawerBtn.click();
              const cell = document.querySelector('#data-grid tbody tr:nth-child(3) td:nth-child(5)');
              if (cell) {
                const rect = cell.getBoundingClientRect();
                cell.dispatchEvent(new MouseEvent('contextmenu', {
                  bubbles: true, cancelable: true, clientX: rect.left + 20, clientY: rect.top + 12
                }));
              }
            })()"""
        )
        time.sleep(0.4)
        cdp.screenshot(ASSETS_DIR / "04_sql_drawer_context_menu.jpg")
        # 收起抽屉与右键菜单
        cdp.eval_js(
            """(() => {
              document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
              const drawerBtn = document.getElementById('sql-drawer-toggle');
              if (drawerBtn && drawerBtn.getAttribute('aria-expanded') === 'true') drawerBtn.click();
            })()"""
        )
        time.sleep(0.3)

        # 图 5：双轴交互曲线（切到 agc_trend_points / agc_strategy_commands，真实绘制左轴 + 右轴多条彩色曲线）
        cdp.eval_js(
            """(() => {
              const items = [...document.querySelectorAll('#table-list .table-entry')];
              const target = items.find(el => (el.textContent || '').includes('agc_strategy_commands'))
                || items.find(el => (el.textContent || '').includes('agc_trend_points'));
              if (target) target.querySelector('button.table-item')?.click();
            })()"""
        )
        time.sleep(0.9)
        cdp.eval_js("document.querySelectorAll('dialog[open]').forEach(d => d.close('cancel'))")
        cdp.eval_js(
            """(() => {
              if (document.documentElement.classList.contains('bottom-collapsed')) {
                document.getElementById('toggle-bottom')?.click();
              }
              document.querySelector('[data-bottom-tab="chart"]')?.click();
              const chartSplitter = document.getElementById('bottom-panel');
              if (chartSplitter) document.documentElement.style.setProperty('--bottom-height', '340px');
              document.documentElement.style.setProperty('--bottom-height', '340px');
              const headers = [...document.querySelectorAll('#data-grid thead th')];
              const colIdxOf = (name) => headers.findIndex(th => (th.dataset?.col || th.textContent || '').includes(name));
              const clickPlot = (colName, axisAction) => {
                const idx = colIdxOf(colName);
                if (idx < 0) return;
                const th = headers[idx];
                // 单击列头空白区域选中整列（避免点到排序按钮），或选中第 1~24 行单元格
                const cells = [...document.querySelectorAll(`#data-grid tbody tr td:nth-child(${idx + 1})`)].slice(0, 28);
                if (!cells.length) return;
                cells[0].dispatchEvent(new MouseEvent('mousedown', { bubbles: true, button: 0 }));
                for (let i = 1; i < cells.length; i++) {
                  cells[i].dispatchEvent(new MouseEvent('mouseenter', { bubbles: true, buttons: 1 }));
                  cells[i].dispatchEvent(new MouseEvent('mousemove', { bubbles: true, buttons: 1 }));
                }
                cells[cells.length - 1].dispatchEvent(new MouseEvent('mouseup', { bubbles: true, button: 0 }));
                const r = cells[0].getBoundingClientRect();
                cells[0].dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: r.left + 8, clientY: r.top + 8 }));
                const btn = document.querySelector(`button[data-action="${axisAction}"]`);
                if (btn) btn.click();
              };
              const modeEl = document.getElementById('chart-mode');
              if (modeEl) { modeEl.value = 'columns'; modeEl.dispatchEvent(new Event('change', { bubbles: true })); }
              clickPlot('current_kw', 'chart-left');
              clickPlot('available_kw', 'chart-left');
              clickPlot('target_kw', 'chart-right');
              document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
              const n = document.getElementById('operation-notice');
              if (n) n.hidden = true;
            })()"""
        )
        time.sleep(0.7)
        cdp.screenshot(ASSETS_DIR / "05_interactive_chart.jpg")

        # 图 6：表结构设计页
        cdp.eval_js("document.getElementById('nav-schema')?.click()")
        time.sleep(0.55)
        cdp.screenshot(ASSETS_DIR / "06_schema_editor.jpg")

        # 图 7：采样点定义页（打开「+ 添加采样点」配置对话框展示完整通道/轴/周期配置界面）
        cdp.eval_js("document.getElementById('nav-sample-trends')?.click()")
        time.sleep(0.55)
        cdp.eval_js("document.getElementById('st-add-btn')?.click()")
        time.sleep(0.45)
        cdp.screenshot(ASSETS_DIR / "07_sample_trends.jpg")
        cdp.eval_js("document.querySelectorAll('dialog[open]').forEach(d => d.close('cancel'))")
        time.sleep(0.25)

        # 图 8：运维诊断中心
        cdp.eval_js("document.getElementById('nav-ops')?.click()")
        time.sleep(0.8)
        cdp.screenshot(ASSETS_DIR / "08_ops_center.jpg")

        # 图 9：底部持久化操作日志
        cdp.eval_js(
            """(() => {
              document.getElementById('nav-data')?.click();
              document.querySelector('[data-bottom-tab="logs"]')?.click();
            })()"""
        )
        time.sleep(0.75)
        cdp.screenshot(ASSETS_DIR / "09_audit_logs.jpg")

        # 图 10：外观风格与三语切换面板（展示星穹深色科幻主题「沧溟仙光」实景）
        cdp.eval_js(
            """(() => {
              document.querySelector('[data-bottom-tab="chart"]')?.click();
              const sel = document.getElementById('theme-select');
              if (sel) {
                sel.value = 'sci-fi-cyan';
                sel.dispatchEvent(new Event('change', { bubbles: true }));
              }
              document.getElementById('theme-picker-btn')?.click();
            })()"""
        )
        time.sleep(0.55)
        cdp.screenshot(ASSETS_DIR / "10_theme_scifi_i18n.jpg")

        # 恢复默认浅色主题，避免污染用户浏览器偏好（此处在独立 profile 目录，不影响用户主浏览器）
        print("全部 10 张实景操作截图采集完成。")
    finally:
        if cdp is not None:
            cdp.close()
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
        try:
            import shutil
            shutil.rmtree(profile_dir, ignore_errors=True)
        except Exception:
            pass


def main(argv: list[str] | None = None) -> int:
    global BASE_URL
    parser = argparse.ArgumentParser(description="采集 RTDB Web 实景操作截图")
    config.add_config_arguments(parser, service="sqlite", include_server=True)
    args = parser.parse_args(argv)
    cfg = config.apply_cli_config(args, service="sqlite")
    BASE_URL = f"http://{cfg.host}:{cfg.get_port('sqlite')}"
    capture_all()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
