"""测试统一配置模块 config.py 及各入口程序的 workspace / runtime / scene / host / port 参数优先级。"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch

import config
from web import mcp_server, server as web_server, sqlite_server


def _reserve_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(('127.0.0.1', 0))
        return int(sock.getsockname()[1])


class ConfigModuleTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='rtdb-config-test-')
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.ws_default = self.base / 'ws_default'
        self.ws_override = self.base / 'ws_override'
        (self.ws_default / 'qinling' / 'realtime').mkdir(parents=True)
        (self.ws_default / 'qinling' / 'simulation').mkdir(parents=True)
        (self.ws_default / 'qinling' / 'realtime' / 'rt_a').mkdir(parents=True)
        (self.ws_override / 'custom_scene').mkdir(parents=True)
        (self.ws_override / 'custom_scene' / 'rt_b').mkdir(parents=True)

    def test_defaults_and_override_priority(self):
        with patch.object(config, 'WORKSPACE', str(self.ws_default)), \
                patch.object(config, 'SCENE', 'qinling/realtime'):
            # 1. 不指定任何参数：完全采用 config.py 配置值
            effective, scene = config.resolve_workspace_root()
            self.assertEqual(effective, (self.ws_default / 'qinling' / 'realtime').resolve())
            self.assertEqual(scene, 'qinling/realtime')

            # 2. 仅指定 workspace：workspace 用指定值，scene 沿用 config.py
            effective, scene = config.resolve_workspace_root(workspace=self.ws_override)
            self.assertEqual(effective, (self.ws_override / 'qinling' / 'realtime').resolve())
            self.assertEqual(scene, 'qinling/realtime')

            # 3. 仅指定 scene：workspace 沿用 config.py，scene 用指定值
            effective, scene = config.resolve_workspace_root(scene='qinling/simulation')
            self.assertEqual(effective, (self.ws_default / 'qinling' / 'simulation').resolve())
            self.assertEqual(scene, 'qinling/simulation')

            # 4. 两者均指定（含显式传空串清空默认 scene）
            effective, scene = config.resolve_workspace_root(workspace=self.ws_override, scene='custom_scene')
            self.assertEqual(effective, (self.ws_override / 'custom_scene').resolve())
            self.assertEqual(scene, 'custom_scene')

            effective, scene = config.resolve_workspace_root(workspace=self.ws_override, scene='')
            self.assertEqual(effective, self.ws_override.resolve())
            self.assertEqual(scene, '')

            # 5. 同时指定 runtime 与 scene 时，目录拼接顺序统一为 <workspace>/<scene>/<runtime>
            effective, scene = config.resolve_workspace_root(
                workspace=self.ws_default,
                runtime='realtime',
                scene='qinling',
            )
            self.assertEqual(effective, (self.ws_default / 'qinling' / 'realtime').resolve())
            self.assertEqual(scene, 'qinling')
            cfg_combo = config.resolve_config(
                workspace=self.ws_default,
                runtime='realtime',
                scene='qinling',
            )
            self.assertEqual(cfg_combo.scene_root_dir, (self.ws_default / 'qinling').resolve())
            self.assertEqual(cfg_combo.runtime_dir, (self.ws_default / 'qinling' / 'realtime').resolve())
            self.assertEqual(cfg_combo.scene_dir, (self.ws_default / 'qinling' / 'realtime').resolve())
            self.assertEqual(cfg_combo.sqldb_dir, (self.ws_default / 'qinling' / 'realtime' / 'sqldb').resolve())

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
        self.assertIsNone(empty.runtime)
        self.assertIsNone(empty.scene)

        args1 = parser.parse_args([
            '--workspace', str(self.ws_override),
            '--runtime', 'rt_b',
            '--scene', 'custom_scene',
        ])
        self.assertEqual(args1.workspace_dir, self.ws_override)
        self.assertEqual(args1.runtime, 'rt_b')
        self.assertEqual(args1.scene, 'custom_scene')

        args2 = parser.parse_args([
            '--workspace-dir', str(self.ws_default),
            '--runtime-name', 'rt_a',
            '--scene', 'qinling/realtime',
        ])
        self.assertEqual(args2.workspace_dir, self.ws_default)
        self.assertEqual(args2.runtime, 'rt_a')
        self.assertEqual(args2.scene, 'qinling/realtime')

    def test_host_port_runtime_defaults_and_overrides_from_config(self):
        free_sqlite_port = _reserve_free_port()
        free_web_port = _reserve_free_port()
        while free_web_port == free_sqlite_port:
            free_web_port = _reserve_free_port()

        clean_env = {k: v for k, v in os.environ.items() if not k.startswith('RTDB_')}
        with patch.dict(os.environ, clean_env, clear=True), \
                patch.object(config, 'WORKSPACE', str(self.ws_default)), \
                patch.object(config, 'RUNTIME', 'rt_a'), \
                patch.object(config, 'SCENE', 'qinling/realtime'), \
                patch.object(config, 'HOST', '127.0.0.1'), \
                patch.object(config, 'PORT', free_sqlite_port), \
                patch.object(config, 'PORTS', {'web': free_web_port, 'sqlite': free_sqlite_port}):
            # 1. sqlite_server 不传 host/port/workspace/runtime/scene，全部取自 config.py
            srv_sqlite = sqlite_server.create_sqlite_server(strict_root=True)
            try:
                self.assertEqual(srv_sqlite.server_address[0], '127.0.0.1')
                self.assertEqual(srv_sqlite.server_address[1], free_sqlite_port)
                self.assertEqual(
                    srv_sqlite.workspaces.root,
                    (self.ws_default / 'qinling' / 'realtime' / 'rt_a').resolve(),
                )
                self.assertEqual(srv_sqlite.workspaces.runtime, 'rt_a')
                self.assertEqual(srv_sqlite.workspaces.scene, 'qinling/realtime')
                listing = srv_sqlite.workspaces.listing(refresh=True)
                self.assertEqual(listing['runtime'], 'rt_a')
                self.assertEqual(listing['scene'], 'qinling/realtime')
            finally:
                srv_sqlite.server_close()

            # 2. web.server 不传 host/port 时，默认使用 config.HOST 与 config.PORTS['web']
            srv_web = web_server.create_server(engine='sqlite', strict_root=True)
            try:
                self.assertEqual(srv_web.server_address[0], '127.0.0.1')
                self.assertEqual(srv_web.server_address[1], free_web_port)
                self.assertEqual(srv_web.workspaces.runtime, 'rt_a')
                self.assertEqual(srv_web.workspaces.scene, 'qinling/realtime')
            finally:
                srv_web.server_close()

            # 3. 显式传 workspace / runtime / scene / port=0 覆盖 config.py
            srv_override = web_server.create_server(
                '127.0.0.1', 0,
                engine='sqlite',
                workspace_dir=self.ws_override,
                runtime='rt_b',
                scene='custom_scene',
            )
            try:
                self.assertGreater(srv_override.server_address[1], 0)
                self.assertEqual(
                    srv_override.workspaces.root,
                    (self.ws_override / 'custom_scene' / 'rt_b').resolve(),
                )
                self.assertEqual(srv_override.workspaces.runtime, 'rt_b')
                self.assertEqual(srv_override.workspaces.scene, 'custom_scene')
            finally:
                srv_override.server_close()

            # 4. mcp_server 默认读取 config.py 的 workspace / runtime / scene，支持参数覆盖
            mcp_default, close_default = mcp_server.create_standalone_mcp_server(strict_root=True)
            try:
                self.assertEqual(
                    mcp_default.toolset.workspaces.root,
                    (self.ws_default / 'qinling' / 'realtime' / 'rt_a').resolve(),
                )
                self.assertEqual(mcp_default.toolset.workspaces.runtime, 'rt_a')
                self.assertEqual(mcp_default.toolset.workspaces.scene, 'qinling/realtime')
            finally:
                close_default()

            mcp_override, close_override = mcp_server.create_standalone_mcp_server(
                workspace_dir=self.ws_override,
                runtime='rt_b',
                scene='custom_scene',
            )
            try:
                self.assertEqual(
                    mcp_override.toolset.workspaces.root,
                    (self.ws_override / 'custom_scene' / 'rt_b').resolve(),
                )
                self.assertEqual(mcp_override.toolset.workspaces.runtime, 'rt_b')
                self.assertEqual(mcp_override.toolset.workspaces.scene, 'custom_scene')
            finally:
                close_override()

    def test_entry_mains_forward_cli_and_fallback_to_config(self):
        captured = {}

        class _DummyServer:
            def __init__(self, workspaces, addr=('127.0.0.1', 8878)):
                self.workspaces = workspaces
                self.server_address = addr

            def serve_forever(self):
                raise KeyboardInterrupt()

            def server_close(self):
                pass

        with patch.object(config, 'WORKSPACE', str(self.ws_default)), \
                patch.object(config, 'RUNTIME', 'rt_a'), \
                patch.object(config, 'SCENE', 'qinling/realtime'), \
                patch.object(config, 'HOST', '127.0.0.1'), \
                patch.object(config, 'PORTS', {'web': 9877, 'sqlite': 9878}):
            def fake_create_sqlite(host, port, **kwargs):
                captured['sqlite'] = {'host': host, 'port': port, **kwargs}
                eff, sc = config.resolve_workspace_root(
                    workspace=kwargs['workspace_dir'],
                    runtime=kwargs['runtime'],
                    scene=kwargs['scene'],
                    root=kwargs['root'],
                )
                rt = config.get_runtime(kwargs['runtime'])
                bind_host = config.get_host(host)
                bind_port = 0 if port == 0 else config.get_port('sqlite', override=port)
                return _DummyServer(type('W', (), {'root': eff, 'runtime': rt, 'scene': sc})(), (bind_host, bind_port))

            with patch.object(sqlite_server, 'create_sqlite_server', side_effect=fake_create_sqlite):
                # 完全不传参数 -> host/port/workspace/runtime/scene 均为 None，交由 config.py 生效
                sqlite_server.main([])
                self.assertIsNone(captured['sqlite']['host'])
                self.assertIsNone(captured['sqlite']['port'])
                self.assertIsNone(captured['sqlite']['workspace_dir'])
                self.assertIsNone(captured['sqlite']['runtime'])
                self.assertIsNone(captured['sqlite']['scene'])
                self.assertTrue(captured['sqlite']['strict_root'])

                # 显式传入全部参数 -> 覆盖 config.py
                sqlite_server.main([
                    '--host', '0.0.0.0',
                    '--port', '9998',
                    '--workspace', str(self.ws_override),
                    '--runtime', 'rt_b',
                    '--scene', 'custom_scene',
                ])
                self.assertEqual(captured['sqlite']['host'], '0.0.0.0')
                self.assertEqual(captured['sqlite']['port'], 9998)
                self.assertEqual(captured['sqlite']['workspace_dir'], self.ws_override)
                self.assertEqual(captured['sqlite']['runtime'], 'rt_b')
                self.assertEqual(captured['sqlite']['scene'], 'custom_scene')

            def fake_create_web(host, port, **kwargs):
                captured['web'] = {'host': host, 'port': port, **kwargs}
                bind_host = config.get_host(host)
                bind_port = 0 if port == 0 else config.get_port('web', override=port)
                return _DummyServer(None, (bind_host, bind_port))

            with patch.object(web_server, 'create_server', side_effect=fake_create_web):
                web_server.main([])
                self.assertIsNone(captured['web']['host'])
                self.assertIsNone(captured['web']['port'])
                self.assertIsNone(captured['web']['workspace_dir'])
                self.assertIsNone(captured['web']['runtime'])
                self.assertIsNone(captured['web']['scene'])

                web_server.main([
                    '--host', '0.0.0.0',
                    '--port', '9997',
                    '--workspace', str(self.ws_override),
                    '--runtime', 'rt_b',
                    '--scene', 'custom_scene',
                ])
                self.assertEqual(captured['web']['host'], '0.0.0.0')
                self.assertEqual(captured['web']['port'], 9997)
                self.assertEqual(captured['web']['workspace_dir'], self.ws_override)
                self.assertEqual(captured['web']['runtime'], 'rt_b')
                self.assertEqual(captured['web']['scene'], 'custom_scene')

            def fake_create_mcp(**kwargs):
                captured['mcp'] = kwargs
                eff, sc = config.resolve_workspace_root(
                    workspace=kwargs['workspace_dir'],
                    runtime=kwargs['runtime'],
                    scene=kwargs['scene'],
                    root=kwargs['root'],
                )
                rt = config.get_runtime(kwargs['runtime'])
                dummy_mcp = type(
                    'M', (),
                    {'toolset': type('T', (), {'workspaces': type('W', (), {'root': eff, 'runtime': rt, 'scene': sc})()})()},
                )()
                return dummy_mcp, (lambda: None)

            with patch.object(mcp_server, 'create_standalone_mcp_server', side_effect=fake_create_mcp), \
                    patch.object(mcp_server, 'serve_stdio', side_effect=KeyboardInterrupt()):
                mcp_server.main([])
                self.assertIsNone(captured['mcp']['workspace_dir'])
                self.assertIsNone(captured['mcp']['runtime'])
                self.assertIsNone(captured['mcp']['scene'])

                mcp_server.main(['--runtime', 'rt_b', '--scene', 'custom_scene'])
                self.assertIsNone(captured['mcp']['workspace_dir'])
                self.assertEqual(captured['mcp']['runtime'], 'rt_b')
                self.assertEqual(captured['mcp']['scene'], 'custom_scene')


if __name__ == '__main__':
    unittest.main()
