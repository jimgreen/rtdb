"""测试统一配置模块 config.py 及各入口程序的 workspace / scene 参数优先级。"""
from __future__ import annotations

import argparse
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import config
from web import mcp_server, server as web_server, sqlite_server


class ConfigModuleTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='rtdb-config-test-')
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.ws_default = self.base / 'ws_default'
        self.ws_override = self.base / 'ws_override'
        (self.ws_default / 'realtime' / 'qinling').mkdir(parents=True)
        (self.ws_default / 'simulation' / 'qinling').mkdir(parents=True)
        (self.ws_override / 'custom_scene').mkdir(parents=True)

    def test_defaults_and_override_priority(self):
        with patch.object(config, 'WORKSPACE', str(self.ws_default)), \
                patch.object(config, 'SCENE', 'realtime/qinling'):
            # 1. 不指定任何参数：完全采用 config.py 配置值
            effective, scene = config.resolve_workspace_root()
            self.assertEqual(effective, (self.ws_default / 'realtime' / 'qinling').resolve())
            self.assertEqual(scene, 'realtime/qinling')

            # 2. 仅指定 workspace：workspace 用指定值，scene 沿用 config.py
            effective, scene = config.resolve_workspace_root(workspace=self.ws_override)
            self.assertEqual(effective, (self.ws_override / 'realtime' / 'qinling').resolve())
            self.assertEqual(scene, 'realtime/qinling')

            # 3. 仅指定 scene：workspace 沿用 config.py，scene 用指定值
            effective, scene = config.resolve_workspace_root(scene='simulation/qinling')
            self.assertEqual(effective, (self.ws_default / 'simulation' / 'qinling').resolve())
            self.assertEqual(scene, 'simulation/qinling')

            # 4. 两者均指定（含显式传空串清空默认 scene）
            effective, scene = config.resolve_workspace_root(workspace=self.ws_override, scene='custom_scene')
            self.assertEqual(effective, (self.ws_override / 'custom_scene').resolve())
            self.assertEqual(scene, 'custom_scene')

            effective, scene = config.resolve_workspace_root(workspace=self.ws_override, scene='')
            self.assertEqual(effective, self.ws_override.resolve())
            self.assertEqual(scene, '')

    def test_scene_rejects_traversal_and_absolute_paths(self):
        with self.assertRaises(ValueError):
            config.normalize_scene('../outside')
        with self.assertRaises(ValueError):
            config.normalize_scene('/etc/passwd')
        with self.assertRaises(ValueError):
            config.normalize_scene('C:\\Windows')

    def test_cli_arg_helper(self):
        parser = config.add_workspace_scene_args(argparse.ArgumentParser())
        # 未指定时均为 None，交由 config.py 决定
        empty = parser.parse_args([])
        self.assertIsNone(empty.workspace_dir)
        self.assertIsNone(empty.scene)

        args1 = parser.parse_args(['--workspace', str(self.ws_override), '--scene', 'custom_scene'])
        self.assertEqual(args1.workspace_dir, self.ws_override)
        self.assertEqual(args1.scene, 'custom_scene')

        args2 = parser.parse_args(['--workspace-dir', str(self.ws_default), '--scene', 'realtime/qinling'])
        self.assertEqual(args2.workspace_dir, self.ws_default)
        self.assertEqual(args2.scene, 'realtime/qinling')

    def test_sqlite_and_server_and_mcp_factories_use_config_and_overrides(self):
        with patch.object(config, 'WORKSPACE', str(self.ws_default)), \
                patch.object(config, 'SCENE', 'realtime/qinling'):
            # 1. sqlite_server：未传参数回退 config.py
            srv_default = sqlite_server.create_sqlite_server('127.0.0.1', 0, strict_root=True)
            try:
                self.assertEqual(srv_default.workspaces.root, (self.ws_default / 'realtime' / 'qinling').resolve())
                self.assertEqual(srv_default.workspaces.scene, 'realtime/qinling')
            finally:
                srv_default.server_close()

            # 2. web.server：显式传 workspace 与 scene 覆盖 config.py
            srv_override = web_server.create_server(
                '127.0.0.1', 0,
                engine='sqlite',
                workspace_dir=self.ws_override,
                scene='custom_scene',
            )
            try:
                self.assertEqual(srv_override.workspaces.root, (self.ws_override / 'custom_scene').resolve())
                self.assertEqual(srv_override.workspaces.scene, 'custom_scene')
            finally:
                srv_override.server_close()

            # 3. mcp_server：未传参数回退 config.py，传入参数覆盖
            mcp_default, close_default = mcp_server.create_standalone_mcp_server(strict_root=True)
            try:
                self.assertEqual(mcp_default.toolset.workspaces.root, (self.ws_default / 'realtime' / 'qinling').resolve())
                self.assertEqual(mcp_default.toolset.workspaces.scene, 'realtime/qinling')
            finally:
                close_default()

            mcp_override, close_override = mcp_server.create_standalone_mcp_server(
                workspace_dir=self.ws_default,
                scene='simulation/qinling',
            )
            try:
                self.assertEqual(mcp_override.toolset.workspaces.root, (self.ws_default / 'simulation' / 'qinling').resolve())
                self.assertEqual(mcp_override.toolset.workspaces.scene, 'simulation/qinling')
            finally:
                close_override()

    def test_entry_mains_forward_cli_and_fallback_to_config(self):
        captured = {}

        class _DummyServer:
            def __init__(self, workspaces):
                self.workspaces = workspaces

            def serve_forever(self):
                raise KeyboardInterrupt()

            def server_close(self):
                pass

        with patch.object(config, 'WORKSPACE', str(self.ws_default)), \
                patch.object(config, 'SCENE', 'realtime/qinling'):
            def fake_create_sqlite(host, port, **kwargs):
                captured['sqlite'] = kwargs
                eff, sc = config.resolve_workspace_root(
                    workspace=kwargs['workspace_dir'],
                    scene=kwargs['scene'],
                    root=kwargs['root'],
                )
                return _DummyServer(type('W', (), {'root': eff, 'scene': sc})())

            with patch.object(sqlite_server, 'create_sqlite_server', side_effect=fake_create_sqlite):
                # 不传参数 -> 命令行传 None，由 config.py 生效
                sqlite_server.main(['--port', '0'])
                self.assertIsNone(captured['sqlite']['workspace_dir'])
                self.assertIsNone(captured['sqlite']['scene'])
                self.assertTrue(captured['sqlite']['strict_root'])

                # 显式传入 --workspace 与 --scene -> 覆盖 config.py
                sqlite_server.main(['--port', '0', '--workspace', str(self.ws_override), '--scene', 'custom_scene'])
                self.assertEqual(captured['sqlite']['workspace_dir'], self.ws_override)
                self.assertEqual(captured['sqlite']['scene'], 'custom_scene')

            def fake_create_web(host, port, **kwargs):
                captured['web'] = kwargs
                return _DummyServer(None)

            with patch.object(web_server, 'create_server', side_effect=fake_create_web):
                web_server.main(['--port', '0', '--workspace', str(self.ws_override), '--scene', 'custom_scene'])
                self.assertEqual(captured['web']['workspace_dir'], self.ws_override)
                self.assertEqual(captured['web']['scene'], 'custom_scene')

            def fake_create_mcp(**kwargs):
                captured['mcp'] = kwargs
                eff, sc = config.resolve_workspace_root(
                    workspace=kwargs['workspace_dir'],
                    scene=kwargs['scene'],
                    root=kwargs['root'],
                )
                dummy_mcp = type('M', (), {'toolset': type('T', (), {'workspaces': type('W', (), {'root': eff, 'scene': sc})()})()})()
                return dummy_mcp, (lambda: None)

            with patch.object(mcp_server, 'create_standalone_mcp_server', side_effect=fake_create_mcp), \
                    patch.object(mcp_server, 'serve_stdio', side_effect=KeyboardInterrupt()):
                mcp_server.main(['--scene', 'simulation/qinling'])
                self.assertIsNone(captured['mcp']['workspace_dir'])
                self.assertEqual(captured['mcp']['scene'], 'simulation/qinling')


if __name__ == '__main__':
    unittest.main()
