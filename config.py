"""RTDB 全局运行配置模块（workspace 与 scene）。

使用约定：
1. 各入口程序与服务工厂函数默认从本模块读取 ``WORKSPACE`` 与 ``SCENE``；
2. 当命令行参数或函数调用显式指定 ``workspace`` / ``scene`` 时，
   优先使用显式指定值；未指定（``None``）时才回退至本模块配置值。
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path, PurePosixPath, PureWindowsPath

# RTDB 仓库根目录
PROJECT_ROOT: Path = Path(__file__).resolve().parent

# 默认工作区根目录：支持绝对路径，或相对于 PROJECT_ROOT 的相对路径
WORKSPACE: str = "../workspace"

# 默认场景子路径（相对于 WORKSPACE，例如 "realtime/qinling"、"simulation/qinling"；
# 留空 "" 表示直接使用 WORKSPACE 根目录）
SCENE: str = ""


def normalize_scene(value: str | os.PathLike[str] | None) -> str:
    """规范化并校验场景相对路径，禁止绝对路径与向上穿越（..）。"""
    if value is None:
        return ""
    raw = os.fspath(value).strip()
    if not raw or raw in (".", "./", ".\\"):
        return ""
    if PureWindowsPath(raw).is_absolute() or PurePosixPath(raw).is_absolute() or raw.startswith(("/", "\\")):
        raise ValueError(f"scene 必须是相对于 workspace 的子路径，不能使用绝对路径：{raw!r}")
    parts: list[str] = []
    for part in raw.replace("\\", "/").split("/"):
        if not part or part == ".":
            continue
        if part == "..":
            raise ValueError(f"scene 不能包含向上穿越路径 '..'：{raw!r}")
        parts.append(part)
    return "/".join(parts)


def get_workspace(
    workspace: str | os.PathLike[str] | None = None,
    *,
    root: str | os.PathLike[str] | None = None,
) -> Path:
    """获取生效的 workspace 根目录（显式参数优先，否则取 config.WORKSPACE）。"""
    base = Path(root).resolve() if root is not None else PROJECT_ROOT
    selected = WORKSPACE if workspace is None else workspace
    if isinstance(selected, str) and not selected.strip():
        selected = WORKSPACE
    candidate = Path(selected)
    if not candidate.is_absolute():
        candidate = base / candidate
    return Path(os.path.abspath(candidate))


def get_scene(scene: str | os.PathLike[str] | None = None) -> str:
    """获取生效的场景路径（显式 scene 参数优先，否则取 config.SCENE）。"""
    if scene is not None:
        return normalize_scene(scene)
    return normalize_scene(SCENE)


def resolve_workspace_root(
    workspace: str | os.PathLike[str] | None = None,
    scene: str | os.PathLike[str] | None = None,
    *,
    root: str | os.PathLike[str] | None = None,
) -> tuple[Path, str]:
    """解析最终生效的工作目录路径与场景名称：``(effective_root, active_scene)``。"""
    workspace_root = get_workspace(workspace, root=root)
    active_scene = get_scene(scene)
    if not active_scene:
        return workspace_root, ""
    effective = Path(os.path.abspath(workspace_root / active_scene))
    try:
        effective.relative_to(workspace_root)
    except ValueError as error:
        raise ValueError(f"scene 路径不能超出 workspace 根目录：{active_scene!r}") from error
    return effective, active_scene


def add_workspace_scene_args(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    """为入口程序 CLI 解析器统一注册 workspace 与 scene 参数。"""
    parser.add_argument(
        "--workspace",
        "--workspace-dir",
        dest="workspace_dir",
        type=Path,
        default=None,
        help="工作区根目录（支持绝对路径或相对 --root 路径；未指定时读取 config.WORKSPACE）",
    )
    parser.add_argument(
        "--scene",
        dest="scene",
        type=str,
        default=None,
        help="场景名称或子路径（相对于 workspace；未指定时读取 config.SCENE）",
    )
    return parser
