"""RTDB Web 服务后台脱离运行适配器（优先委托共享模块 D:\\codex\\web_daemon.py）。

若独立部署环境中不存在父级共享模块，则自动回退到内置完整同逻辑实现，
确保 Windows / Linux / macOS 下关闭终端窗口均不会终止 Web 服务。
"""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Mapping, Sequence


def _load_shared_module():
    """优先动态加载工作区父级公共模块 D:\\codex\\web_daemon.py。"""
    try:
        shared_path = Path(__file__).resolve().parents[2] / "web_daemon.py"
    except IndexError:
        return None
    if not shared_path.is_file():
        return None
    try:
        spec = importlib.util.spec_from_file_location("_codex_shared_web_daemon", str(shared_path))
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        required = ("maybe_daemonize", "strip_daemon_flags", "detached_popen_kwargs")
        if all(callable(getattr(module, name, None)) for name in required):
            return module
    except Exception:
        return None
    return None


_SHARED = _load_shared_module()

_DAEMON_CHILD_ENV = "_SCADA_WEB_DAEMON_CHILD"
_DAEMON_FLAGS = frozenset({"--daemon", "--background"})
_FOREGROUND_FLAGS = frozenset({"--foreground"})


def _env_truthy(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _in_test_runner() -> bool:
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return True
    if "unittest" in sys.modules:
        main_mod = sys.modules.get("__main__")
        main_file = str(getattr(main_mod, "__file__", "") or "").lower()
        if "unittest" in main_file or "pytest" in main_file:
            return True
    return False


def _is_interactive_console() -> bool:
    if _in_test_runner():
        return False
    try:
        stdin_tty = bool(sys.stdin is not None and hasattr(sys.stdin, "isatty") and sys.stdin.isatty())
        stdout_tty = bool(sys.stdout is not None and hasattr(sys.stdout, "isatty") and sys.stdout.isatty())
        return stdin_tty and stdout_tty
    except Exception:
        return False


def _fallback_strip_daemon_flags(argv: Sequence[str] | None = None) -> tuple[list[str], bool, bool]:
    raw = list(sys.argv[1:] if argv is None else argv)
    cleaned: list[str] = []
    explicit_daemon = False
    explicit_foreground = False
    for token in raw:
        if token in _DAEMON_FLAGS:
            explicit_daemon = True
        elif token in _FOREGROUND_FLAGS:
            explicit_foreground = True
        else:
            cleaned.append(token)
    return cleaned, explicit_daemon, explicit_foreground


def _fallback_detached_popen_kwargs(*, inherit_console: bool = False) -> dict[str, object]:
    if os.name == "nt":
        if inherit_console:
            return {
                "creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200),
                "close_fds": True,
            }
        flags = (
            getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        )
        return {"creationflags": flags, "close_fds": True}
    return {"start_new_session": True, "close_fds": True}


def _tail_text(path: Path, max_bytes: int = 4096) -> str:
    try:
        data = path.read_bytes()
        if len(data) > max_bytes:
            data = data[-max_bytes:]
        return data.decode("utf-8", errors="replace").strip()
    except OSError:
        return ""


def _safe_print(text: str) -> None:
    try:
        print(text, flush=True)
    except OSError:
        pass


def _fallback_maybe_daemonize(
    service_name: str,
    *,
    module: str | None = None,
    script: str | os.PathLike[str] | None = None,
    argv: Sequence[str] | None = None,
    cwd: str | os.PathLike[str] | None = None,
    log_dir: str | os.PathLike[str] | None = None,
    url_hint: str = "",
    extra_env: Mapping[str, str] | None = None,
    wait_seconds: float = 0.8,
) -> tuple[bool, list[str]]:
    cleaned, explicit_daemon, explicit_foreground = _fallback_strip_daemon_flags(argv)
    if any(flag in cleaned for flag in ("-h", "--help", "--version")):
        return False, cleaned
    if os.environ.get(_DAEMON_CHILD_ENV) == "1":
        return False, cleaned
    if explicit_foreground or _env_truthy("SCADA_FOREGROUND"):
        return False, cleaned
    want_daemon = explicit_daemon or _env_truthy("SCADA_DAEMON") or _is_interactive_console()
    if not want_daemon:
        return False, cleaned

    work_dir = Path(cwd).resolve() if cwd is not None else Path.cwd().resolve()
    target_log_dir = Path(log_dir).resolve() if log_dir is not None else (work_dir / "logs")
    target_log_dir.mkdir(parents=True, exist_ok=True)

    safe_name = "".join(ch if ch.isalnum() or ch in ("-", "_", ".") else "_" for ch in service_name).strip("_") or "web"
    stdout_path = target_log_dir / f"{safe_name}.stdout.log"
    stderr_path = target_log_dir / f"{safe_name}.stderr.log"
    pid_path = target_log_dir / f"{safe_name}.pid"

    if module:
        cmd = [sys.executable, "-X", "utf8", "-B", "-m", module, *cleaned]
    elif script is not None:
        cmd = [sys.executable, "-X", "utf8", "-B", str(Path(script).resolve()), *cleaned]
    else:
        cmd = [sys.executable, "-X", "utf8", "-B", str(Path(sys.argv[0]).resolve()), *cleaned]

    child_env = dict(os.environ)
    child_env[_DAEMON_CHILD_ENV] = "1"
    child_env["PYTHONIOENCODING"] = "utf-8"
    if extra_env:
        child_env.update({str(k): str(v) for k, v in extra_env.items()})

    popen_kwargs = _fallback_detached_popen_kwargs(inherit_console=False)
    with open(stdout_path, "ab") as out_fp, open(stderr_path, "ab") as err_fp:
        banner = f"\n=== [{time.strftime('%Y-%m-%d %H:%M:%S')}] starting {service_name} ===\n".encode("utf-8")
        out_fp.write(banner)
        out_fp.flush()
        proc = subprocess.Popen(
            cmd,
            cwd=str(work_dir),
            env=child_env,
            stdin=subprocess.DEVNULL,
            stdout=out_fp,
            stderr=err_fp,
            **popen_kwargs,
        )

    deadline = time.monotonic() + max(0.2, float(wait_seconds))
    while time.monotonic() < deadline:
        rc = proc.poll()
        if rc is not None:
            err_tail = _tail_text(stderr_path) or _tail_text(stdout_path)
            _safe_print(f"[启动失败] {service_name} 后台进程已退出 (code={rc})")
            if err_tail:
                _safe_print(err_tail)
            raise SystemExit(rc if rc != 0 else 1)
        time.sleep(0.05)

    try:
        pid_path.write_text(f"{proc.pid}\n", encoding="utf-8")
    except OSError:
        pass

    msg_parts = [f"[后台运行] {service_name} 已脱离终端启动 (PID={proc.pid})"]
    if url_hint:
        msg_parts.append(f"地址: {url_hint}")
    msg_parts.append(f"日志: {stdout_path}")
    msg_parts.append("关闭当前窗口不会停止服务（前台调试请加 --foreground）")
    _safe_print(" | ".join(msg_parts))
    return True, cleaned


if _SHARED is not None:
    strip_daemon_flags = _SHARED.strip_daemon_flags
    detached_popen_kwargs = _SHARED.detached_popen_kwargs
    maybe_daemonize = _SHARED.maybe_daemonize
else:
    strip_daemon_flags = _fallback_strip_daemon_flags
    detached_popen_kwargs = _fallback_detached_popen_kwargs
    maybe_daemonize = _fallback_maybe_daemonize


__all__ = [
    "detached_popen_kwargs",
    "maybe_daemonize",
    "strip_daemon_flags",
]
