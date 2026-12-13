#!/usr/bin/python3
# -*- coding: utf-8 -*-
# Copyright © 2025 Song Feng.

"""systemd socket activation 单元生成的测试。"""

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from xspawner import service
from xspawner.constants import Config
from xspawner.service import generate_service_file, generate_socket_file


def _config(**overrides):
    fields = dict(
        id="demo", app="helloworld", host="localhost", port=9001,
        access="127.0.0.1", parent="admin", log=True, severity="info",
        ssl=False, certfile="", keyfile="", additional="",
    )
    fields.update(overrides)
    return Config(**fields)


@mock.patch.object(service, "CLUSTER", "cluster1")
class UnitGenerationTests(unittest.TestCase):
    def test_restore_recreates_only_registered_descendants(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db_path = root / "cluster1.db"
            parent = _config(id="parent", port=9001)
            leaf = _config(id="leaf", parent="parent", port="9002", ssl=True)
            conflict = _config(id="conflict", port=8000)
            orphan = _config(id="orphan", parent="unreachable", port=9003)
            with closing(sqlite3.connect(db_path)) as db, db:
                for table, configs in (
                    ("t_admin", (parent, conflict)),
                    ("t_parent", (leaf,)),
                    ("t_unreachable", (orphan,)),
                ):
                    db.execute(f"CREATE TABLE {table} (id TEXT, agg TEXT, value TEXT)")
                    db.executemany(f"INSERT INTO {table} VALUES (?, ?, ?)", [
                        (config.id, "Children", json.dumps(config._asdict()))
                        for config in configs
                    ])
                legacy = _config(id="legacy", port=9004)._asdict()
                legacy["plugin"] = legacy.pop("app")
                db.execute("INSERT INTO t_admin VALUES (?, ?, ?)",
                           ("legacy", "Children", json.dumps(legacy)))

            original_db = db_path.read_bytes()
            units = root / "units"
            with mock.patch.object(service, "LOCAL_DB", db_path), \
                    mock.patch.object(service, "SERVICE_DIR", str(units)), \
                    mock.patch.object(Path, "symlink_to", autospec=True) as symlink:
                self.assertEqual(service.restore_service_units(
                    "admin", 8000, "https://xspawner.lan:8000"
                ), 2)

            self.assertEqual(db_path.read_bytes(), original_db)
            self.assertIn("PartOf=cluster1-parent.service",
                          (units / "cluster1-leaf.service").read_text())
            self.assertIn('Environment="XSPAWNER_PARENT_ADDR=https://xspawner.lan:8000"',
                          (units / "cluster1-leaf.service").read_text())
            self.assertIn("ListenStream=127.0.0.1:9002",
                          (units / "cluster1-leaf.socket").read_text())
            symlink.assert_any_call(units / "sockets.target.wants/cluster1-leaf.socket",
                                    units / "cluster1-leaf.socket")
            self.assertFalse((units / "cluster1-conflict.service").exists())
            self.assertFalse((units / "cluster1-orphan.service").exists())
            self.assertFalse((units / "cluster1-legacy.service").exists())

    def test_service_requires_socket(self):
        text = generate_service_file(_config())
        self.assertIn("Requires=cluster1-admin.service cluster1-demo.socket", text)
        self.assertIn("After=cluster1-admin.service cluster1-demo.socket", text)
        self.assertIn("PartOf=cluster1-admin.service", text)
        self.assertIn("TimeoutStopSec=30", text)

    def test_child_unit_receives_parent_proxy_address(self):
        text = generate_service_file(_config(), "http://xspawner.lan:8000")
        self.assertIn('Environment="XSPAWNER_PARENT_ADDR=http://xspawner.lan:8000"', text)

    def test_root_service_after_network(self):
        text = generate_service_file(_config(parent=""))
        # network.target 只保留在 After 中，不再作为 Requires
        self.assertIn("Requires=cluster1-demo.socket", text)
        self.assertIn("After=network.target cluster1-demo.socket", text)
        self.assertNotIn("Requires=network.target", text)
        self.assertNotIn("PartOf=", text)

    def test_socket_listen_address(self):
        text = generate_socket_file(_config())
        self.assertIn("ListenStream=127.0.0.1:9001", text)
        self.assertIn("Service=cluster1-demo.service", text)
        self.assertIn("PartOf=cluster1-admin.service", text)

    def test_service_lifecycle_writes_http_and_loopback_for_children(self):
        config = _config(access="0.0.0.0", ssl=True, certfile="root.crt", keyfile="root.key")
        parent_addr = "https://xspawner.lan:8000"
        for action in (service.open_service, service.upgrade_service):
            with self.subTest(action=action.__name__), tempfile.TemporaryDirectory() as directory:
                with mock.patch.object(service, "SERVICE_DIR", directory), \
                        mock.patch.object(service, "_run_systemctl", return_value=True), \
                        mock.patch.object(service, "get_service_status", return_value={}), \
                        mock.patch.object(service, "socket_active", return_value=True), \
                        mock.patch.object(service.subprocess, "run"):
                    self.assertTrue(action(config, parent_addr))
                unit = (Path(directory) / "cluster1-demo.service").read_text()
                socket = (Path(directory) / "cluster1-demo.socket").read_text()
                self.assertIn(f'Environment="XSPAWNER_PARENT_ADDR={parent_addr}"', unit)
                self.assertIn("--host 127.0.0.1", unit)
                self.assertIn("--access 127.0.0.1", unit)
                self.assertNotIn("--ssl", unit)
                self.assertNotIn("--certfile", unit)
                self.assertNotIn("--keyfile", unit)
                self.assertIn("ListenStream=127.0.0.1:9001", socket)

    def test_existing_child_unit_matches_service_identity_and_parent(self):
        config = _config()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cluster1-demo.service"
            path.write_text(generate_service_file(config))
            self.assertTrue(service._unit_belongs_to(path, config))
            self.assertFalse(service._unit_belongs_to(path, config._replace(parent="other")))

    def test_socket_without_parent_has_no_partof(self):
        text = generate_socket_file(_config(parent=""))
        self.assertNotIn("PartOf=", text)

    def test_service_status_explicitly_selects_service_unit(self):
        with mock.patch.object(service, "_get_unit_status") as status:
            service.get_service_status("demo.socket")
        status.assert_called_once_with("cluster1-demo.socket.service")


@mock.patch.object(service, "CLUSTER", "cluster1")
class UnitCleanupTests(unittest.TestCase):
    def test_systemctl_failure_preserves_unit_files(self):
        for command in ("stop_socket", "disable_socket", "stop_service", "disable_service"):
            with self.subTest(command=command), tempfile.TemporaryDirectory() as directory:
                unit_files = [Path(directory) / name
                              for name in ("cluster1-demo.service", "cluster1-demo.socket")]
                for path in unit_files:
                    path.touch()
                with mock.patch.object(service, "SERVICE_DIR", directory), \
                        mock.patch.multiple(service, **{
                            name: mock.Mock(return_value=name != command)
                            for name in ("stop_socket", "disable_socket",
                                         "stop_service", "disable_service")
                        }), mock.patch.object(service, "reload_systemd") as reload:
                    self.assertFalse(service.close_service("demo"))
                reload.assert_not_called()
                self.assertTrue(all(path.is_file() for path in unit_files))

    def test_cleanup_can_retry_reload_after_units_have_been_removed(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "cluster1-demo.service").touch()
            (Path(directory) / "cluster1-demo.socket").touch()
            with mock.patch.object(service, "SERVICE_DIR", directory), \
                    mock.patch.object(service, "_run_systemctl") as run, \
                    mock.patch.object(service, "_get_unit_status", return_value={
                        "LoadState": "not-found", "ActiveState": "inactive"}):
                run.side_effect = [True, True, True, True, False, True]
                self.assertFalse(service.close_service("demo"))
                self.assertTrue(service.close_service("demo"))
            self.assertEqual(run.call_args_list[-2:], [mock.call(["daemon-reload"])] * 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
