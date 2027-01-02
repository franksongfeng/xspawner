#!/usr/bin/python3
# -*- coding: utf-8 -*-
# Copyright © 2025 Song Feng.

"""服务 id / 应用名校验与应用路径安全的单元测试。

运行：
    python -m unittest discover -s xspawner/tests -t . -v

不需要 systemd；方法级用例会用 mock 替换 open_service / wait_port_sync 等。
若本机缺少 pycurl（xspawner.xspawner 无法导入），方法级用例自动跳过。
"""

import asyncio
import io
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock
from uuid import UUID

from tornado.testing import AsyncTestCase, gen_test

from xspawner import service, validation
from xspawner.constants import Config
from xspawner.validation import (
    is_valid_app_name,
    is_valid_port,
    is_valid_service_id,
    app_realpath,
)

try:
    from xspawner import xspawner as xs
except Exception as exc:            # pragma: no cover - 仅影响无 pycurl 的开发机
    xs = None
    XS_IMPORT_ERROR = exc
else:
    XS_IMPORT_ERROR = None

SKIP_REASON = "xspawner.xspawner 无法导入: {}".format(XS_IMPORT_ERROR)


class ClusterNameTests(unittest.TestCase):
    def read_cluster(self, name=None):
        env = os.environ.copy()
        if name is None:
            env.pop("XSPAWNER_CLUSTER", None)
        else:
            env["XSPAWNER_CLUSTER"] = name
        return subprocess.run(
            [sys.executable, "-c", "from xspawner.constants import CLUSTER; print(CLUSTER)"],
            env=env, capture_output=True, text=True,
        )

    def test_defaults_to_default_when_unset(self):
        process = self.read_cluster()
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(process.stdout, "default\n")

    def test_accepts_lowercase_digits_and_underscores(self):
        for name in ("test_01", "123", "_"):
            with self.subTest(name=name):
                process = self.read_cluster(name)
                self.assertEqual(process.returncode, 0, process.stderr)
                self.assertEqual(process.stdout, name + "\n")

    def test_rejects_invalid_names_before_use(self):
        for name in ("", "Test_01", "test-1", "test.1", " test", "test\n", "test/1", "测试"):
            with self.subTest(name=name):
                process = self.read_cluster(name)
                self.assertNotEqual(process.returncode, 0)
                self.assertIn("Invalid XSPAWNER_CLUSTER", process.stderr)


class ServiceIdTests(unittest.TestCase):
    def test_accepts_normal_ids(self):
        for value in ("admin", "example-com", "10-0-0-5", "a.b", "_x", "A1"):
            self.assertTrue(is_valid_service_id(value), value)

    def test_accepts_max_length(self):
        self.assertTrue(is_valid_service_id("a" * 64))

    def test_rejects_bad_ids(self):
        for value in ("", ".", "..", "a/b", "a b", "a\tb", "管理员",
                      "a" * 65, "../etc/passwd", "a:b", None, 123, ["admin"]):
            self.assertFalse(is_valid_service_id(value), repr(value))


class AppNameTests(unittest.TestCase):
    def test_accepts_module_names(self):
        for value in ("administrator", "foo", "_tmp", "App2"):
            self.assertTrue(is_valid_app_name(value), value)

    def test_rejects_bad_names(self):
        for value in ("", ".", "..", ".administrator", "administrator.encryption",
                      "a-b", "a/b", "../x", "a b", "管理员", "1abc", "a" * 65,
                      None, 1):
            self.assertFalse(is_valid_app_name(value), repr(value))


class PortTests(unittest.TestCase):
    def test_accepts_ports(self):
        for value in (1, 8000, 65535, "8080", 8000.0):
            self.assertTrue(is_valid_port(value), value)

    def test_rejects_ports(self):
        for value in (0, -1, 65536, "0", "abc", "", None, True, 1.5, " 8000"):
            self.assertFalse(is_valid_port(value), repr(value))


class AppRealpathTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.old_cwd = os.getcwd()
        self.apps = os.path.join(self.tmp, "apps")
        patcher = mock.patch.object(validation, "APP_DIR", self.apps)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.makedirs(os.path.join(self.apps, "foo"))
        os.chdir(self.tmp)

    def tearDown(self):
        os.chdir(self.old_cwd)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_inside_apps(self):
        target = app_realpath("foo", "foo.py")
        self.assertTrue(target.startswith(os.path.realpath(self.apps) + os.sep))

    def test_rejects_escape(self):
        for parts in (("../foo",), ("/etc/passwd",), ("foo", "..", "..", "bar")):
            with self.assertRaises(ValueError, msg=str(parts)):
                app_realpath(*parts)

    def test_rejects_empty(self):
        with self.assertRaises(ValueError):
            app_realpath()

    def test_rejects_symlink_escape(self):
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(outside)
        link = os.path.join(self.apps, "link")
        try:
            os.symlink(outside, link)
        except (OSError, NotImplementedError):      # Windows 无权限时跳过
            self.skipTest("当前平台不允许创建符号链接")
        with self.assertRaises(ValueError):
            app_realpath("link", "x.py")


class _NullLogger:
    def debug(self, *args, **kwargs):
        pass

    info = warning = error = critical = debug


def _make_config(**overrides):
    fields = dict(
        id="admin", app="demo", host="example.com", port=8000,
        access="127.0.0.1", parent="", log=True, severity="info",
        ssl=False, certfile="", keyfile="", additional="",
    )
    fields.update(overrides)
    return Config(**fields)


def _bare_server(config=None):
    """绕过 __init__（不建 Log/HTTPServer），只给方法测试提供最小状态。"""
    srv = object.__new__(xs.Manager)
    srv._config = config or _make_config()
    srv._logger = _NullLogger()
    srv._child_registration_lock = xs.tornado.locks.Lock()
    srv._starting_children = set()
    return srv


@unittest.skipIf(xs is None, SKIP_REASON)
class WorkerAddressTests(unittest.TestCase):
    def test_service_base_classes_cannot_be_instantiated(self):
        for base in (xs.Worker, xs.Manager):
            with self.subTest(base=base), mock.patch.object(xs.Worker, "_instance", None):
                with self.assertRaisesRegex(TypeError, "base class"):
                    base(config=_make_config())
                with self.assertRaisesRegex(TypeError, "base class"):
                    base.getInstance(config=_make_config())

    def test_root_without_tls_uses_http(self):
        srv = _bare_server()
        self.assertEqual(srv.getAddr(), "http://example.com:8000")
        self.assertEqual(srv.getLocalAddr(), "http://127.0.0.1:8000")

    def test_root_administrator_uses_project_version(self):
        from xspawner import __version__

        root = _bare_server(_make_config(app="administrator"))
        self.assertEqual(root.getInfo()["vsn"], __version__)

    def test_administrator_rejects_a_parent(self):
        from xspawner.administrator import Administrator

        with self.assertRaisesRegex(ValueError, "only run as a root service"):
            Administrator(config=_make_config(app="administrator", parent="admin"))

    def test_tls_root_connects_to_children_over_http(self):
        class TestWorker(xs.Worker):
            pass

        ssl_context = object()
        for host in ("example.com", "192.168.1.10"):
            with self.subTest(host=host), mock.patch.object(xs, "Log"), \
                    mock.patch.object(xs, "set_store_logger"), \
                    mock.patch.object(xs, "getSSLContext", return_value=ssl_context), \
                    mock.patch.object(xs.tornado.httpserver, "HTTPServer") as server:
                srv = TestWorker(_make_config(
                    host=host, access="0.0.0.0", ssl=True, certfile="root.crt", keyfile="root.key",
                ))
                self.assertIs(server.call_args.kwargs["ssl_options"], ssl_context)
                self.assertEqual(srv.getConfig().access, "0.0.0.0")
                self.assertEqual(srv.getAddr(), f"https://{host}:8000")
                self.assertEqual(srv.getLocalAddr(), "https://127.0.0.1:8000")
                self.assertEqual(srv.getLocalAddr(8002), "http://127.0.0.1:8002")

    def test_child_uses_root_proxy_address(self):
        class TestWorker(xs.Worker):
            pass

        with mock.patch.object(xs, "Log"), mock.patch.object(xs, "set_store_logger"), \
                mock.patch.object(xs.tornado.httpserver, "HTTPServer") as server, \
                mock.patch.dict(os.environ, {
            "XSPAWNER_PARENT_ADDR": "https://xspawner.lan:8000",
        }):
            srv = TestWorker(_make_config(
                id="job", parent="admin", port=8002, access="0.0.0.0",
                ssl=True, certfile="root.crt", keyfile="root.key",
            ))
            self.assertEqual(srv.getAddr(), "https://xspawner.lan:8000/proxy/job")
            self.assertEqual(srv.getLocalAddr(), "http://127.0.0.1:8002")
            config = srv.getConfig()
            self.assertEqual((config.host, config.access), ("127.0.0.1", "127.0.0.1"))
            self.assertEqual((config.ssl, config.certfile, config.keyfile), (False, "", ""))
            self.assertNotIn("ssl_options", server.call_args.kwargs)


@unittest.skipIf(xs is None, SKIP_REASON)
class ManagerPostTests(AsyncTestCase):
    @gen_test
    async def test_post_parent_uses_immediate_parent_address(self):
        headers = {"Content-Type": "application/json"}
        body = b'{"message":"hello"}'
        for parent, port, scheme, path in (
            ("branch", 8100, "http", "/notify"),
            ("admin", 8000, "https", "/"),
        ):
            with self.subTest(parent=parent), tempfile.TemporaryDirectory() as directory:
                server = _bare_server(_make_config(id="leaf", parent=parent, port=8200))
                unit = Path(directory) / f"{service.unit_name(parent)}.socket"
                unit.write_text(service.generate_socket_file(_make_config(id=parent, port=port)))
                with mock.patch.object(xs, "SERVICE_DIR", directory), \
                        mock.patch.dict(os.environ, {"XSPAWNER_PARENT_ADDR": "https://example.com:8000"}), \
                        mock.patch.object(xs, "postAsync", new_callable=mock.AsyncMock) as post:
                    self.assertIs(await server.postParent(path, headers, body), post.return_value)
                post.assert_awaited_once_with(f"{scheme}://127.0.0.1:{port}{path}", headers, body)

    @gen_test
    async def test_post_child_uses_registered_loopback_port(self):
        server = _bare_server()
        server.getValues = mock.AsyncMock(return_value={
            "registered": _make_config(id="child", parent="admin", port="8100")._asdict(),
        })
        headers = {"Content-Type": "text/plain", "X-Test": "child"}
        body = b"ready"
        with mock.patch.object(xs, "postAsync", new_callable=mock.AsyncMock) as post:
            self.assertIs(
                await server.postChild("child", "status?full=1", headers, body), post.return_value)
        post.assert_awaited_once_with(
            "http://127.0.0.1:8100/status?full=1", headers, body)

    @gen_test
    async def test_post_rejects_missing_parent_and_unregistered_child(self):
        server = _bare_server()
        server.getValues = mock.AsyncMock(return_value={})
        with mock.patch.object(xs, "postAsync", new_callable=mock.AsyncMock) as post:
            with self.assertRaises(RuntimeError):
                await server.postParent("/", {}, b'{}')
            with self.assertRaises(LookupError):
                await server.postChild("unknown", "/", {}, b'{}')
        post.assert_not_awaited()

    @gen_test
    async def test_brothers_use_registrations_from_the_immediate_parent(self):
        leaf = _make_config(id="leaf", parent="branch", port=8200)
        server = _bare_server(leaf)
        records = {
            "self-row": leaf._asdict(),
            "peer-row": leaf._replace(id="peer", port="8201")._asdict(),
            "another-row": leaf._replace(id="another", port=8202)._asdict(),
            "other-parent": leaf._replace(id="other", parent="admin")._asdict(),
        }
        headers = {"Content-Type": "text/plain"}
        body = b"hello"
        with mock.patch.object(xs, "get_service_values", new=mock.AsyncMock(return_value=records)) as read, \
                mock.patch.object(xs, "postAsync", new_callable=mock.AsyncMock) as post:
            self.assertCountEqual(await server.getBrothers(), ["peer", "another"])
            self.assertIs(
                await server.postBrother("peer", "/notify?full=1", headers, body), post.return_value)
        self.assertEqual(read.await_args_list, [mock.call("branch", xs.CHILDREN_AGG)] * 2)
        post.assert_awaited_once_with("http://127.0.0.1:8201/notify?full=1", headers, body)

    @gen_test
    async def test_post_brother_rejects_ineligible_targets(self):
        leaf = _make_config(id="leaf", parent="branch", port=8200)
        server = _bare_server(leaf)
        records = {
            "self-row": leaf._asdict(),
            "other-parent": leaf._replace(id="other", parent="admin", port=8201)._asdict(),
            "invalid-port": leaf._replace(id="bad-port", port=0)._asdict(),
            "own-port": leaf._replace(id="same-port")._asdict(),
        }
        with mock.patch.object(xs, "get_service_values", new=mock.AsyncMock(return_value=records)), \
                mock.patch.object(xs, "postAsync", new_callable=mock.AsyncMock) as post:
            for brother_id in ("leaf", "other", "unknown"):
                with self.subTest(brother_id=brother_id), self.assertRaises(LookupError):
                    await server.postBrother(brother_id, "/", {}, b"{}")
            for brother_id in ("../peer", "bad-port", "same-port"):
                with self.subTest(brother_id=brother_id), self.assertRaises(ValueError):
                    await server.postBrother(brother_id, "/", {}, b"{}")
        post.assert_not_awaited()

    @gen_test
    async def test_root_has_no_brothers(self):
        server = _bare_server()
        with mock.patch.object(server, "_child_records", new_callable=mock.AsyncMock) as read, \
                mock.patch.object(xs, "postAsync", new_callable=mock.AsyncMock) as post:
            self.assertEqual(await server.getBrothers(), [])
            with self.assertRaises(LookupError):
                await server.postBrother("peer", "/", {}, b"{}")
        read.assert_not_awaited()
        post.assert_not_awaited()


@unittest.skipIf(xs is None, SKIP_REASON)
class StartChildTests(AsyncTestCase):
    def setUp(self):
        super().setUp()
        self.srv = _bare_server()
        self.srv._ioloop = self.io_loop
        self.srv.getValues = mock.AsyncMock(return_value={})

    def _patch_runtime(self, open_ok=True):
        return (
            mock.patch.object(xs, "open_service", return_value=open_ok),
            mock.patch.object(xs.tornado.gen, "sleep", new=mock.AsyncMock()),
        )

    async def _start(self, data, stored=None, post_json_return=None,
                     post_json_side_effect=None, ready_return=None,
                     add_ok=True, lookup_results=None):
        def records(value):
            return {"child-row": value} if value is not None else {}

        self.srv.getValues = mock.AsyncMock(
            return_value=records(stored),
            side_effect=[records(value) for value in lookup_results] if lookup_results else None,
        )
        self.srv.addValue = mock.AsyncMock(return_value=add_ok)
        self.srv.postJson = mock.AsyncMock(
            return_value=post_json_return,
            side_effect=post_json_side_effect)
        if ready_return is None:
            child_id = data.get("id", "child") if isinstance(data, dict) else "child"
            ready_return = {"id": child_id, "pid": 321}
        self.srv._wait_http_ready = mock.AsyncMock(return_value=ready_return)
        p_open, p_sleep = self._patch_runtime()
        with p_open as open_mock, p_sleep, mock.patch.object(xs, "close_service", return_value=True):
            rt = await self.srv._start_child(None, data)
        return rt, open_mock

    @gen_test
    async def test_partial_unknown_id_is_rejected(self):
        rt, open_mock = await self._start({"id": "ghost"})
        self.assertFalse(rt)
        open_mock.assert_not_called()

    @gen_test
    async def test_start_child_rejects_administrator(self):
        config = _make_config(id="child", app="administrator", port=8101)
        result, open_mock = await self._start(config._asdict())
        self.assertFalse(result)
        open_mock.assert_not_called()

    @gen_test
    async def test_child_lookups_only_return_valid_configurations_for_this_parent(self):
        child = _make_config(id="child", parent="admin")._asdict()
        self.srv.getValues.return_value = {
            "registered": child,
            "other-parent": dict(child, id="other", parent="elsewhere"),
            "invalid-id": dict(child, id="../invalid"),
            "self": dict(child, id="admin"),
            "incomplete": {"id": "incomplete", "parent": "admin"},
        }
        self.assertEqual(await self.srv.getChildConfigs(), {"child": child})
        self.assertEqual(await self.srv.getChildConfig("child"), child)
        for child_id in ("other", "../invalid", "admin", "incomplete"):
            self.assertIsNone(await self.srv.getChildConfig(child_id))

    @gen_test
    async def test_invalid_id_is_rejected_before_lookup(self):
        for bad in ("../evil", "a/b", "", "管理员", "a" * 65):
            rt, open_mock = await self._start({"id": bad})
            self.assertFalse(rt, bad)
            open_mock.assert_not_called()
            self.srv.getValues.assert_not_called()

    @gen_test
    async def test_full_config_can_create_child(self):
        expected = _make_config(id="child1", host="127.0.0.1", port=8101, parent="admin")
        data = dict(expected._asdict(), parent="another", host="example.com", access="0.0.0.0",
                    ssl=True, certfile="root.crt", keyfile="root.key")
        rt, open_mock = await self._start(data)
        self.assertEqual(rt, {"id": "child1", "pid": 321})
        open_mock.assert_called_once_with(expected, "http://example.com:8000")
        key, value, agg = self.srv.addValue.await_args.args
        self.assertEqual(UUID(key).version, 4)
        self.assertEqual(value, expected._asdict())
        self.assertEqual(agg, "Children")
        self.srv.getValues.assert_awaited_with(agg="Children")

    @gen_test
    async def test_concurrent_registration_reuses_one_uuid(self):
        data = _make_config(id="child1", port=8101, parent="admin")._asdict()
        records = {}

        async def add_value(key, value, agg):
            await asyncio.sleep(0)
            records[key] = value
            return True

        self.srv.getValues.side_effect = lambda *, agg: records.copy()
        self.srv.addValue = mock.AsyncMock(side_effect=add_value)
        first, second = await asyncio.gather(
            self.srv._register_child(data, accept_existing=True),
            self.srv._register_child(data, accept_existing=True),
        )
        self.assertEqual(first, second)
        self.assertEqual(records, {first: data})
        self.assertEqual(UUID(first).version, 4)
        self.srv.addValue.assert_awaited_once_with(first, data, "Children")

    @gen_test
    async def test_event_loop_runs_while_opening_service(self):
        data = _make_config(id="child1", port=8101, parent="admin")._asdict()
        self.srv.getValues.return_value = {"child-row": data}
        self.srv._wait_http_ready = mock.AsyncMock(return_value={"pid": 321})
        self.srv.postJson = mock.AsyncMock(return_value=[])
        callback_ran = threading.Event()

        def slow_open(config, parent_addr):
            self.io_loop.add_callback(callback_ran.set)
            return callback_ran.wait(timeout=3)

        with mock.patch.object(xs, "open_service", side_effect=slow_open) as open_service:
            result = await self.srv._start_child(None, {"id": "child1"})
        open_service.assert_called_once_with(xs.value_to_config(data), "http://example.com:8000")
        self.assertEqual(result, {"id": "child1", "pid": 321})

    @gen_test
    async def test_failed_registration_requires_matching_readback(self):
        data = _make_config(id="child1", host="127.0.0.1", port=8101, parent="admin")._asdict()
        for registered in (None, dict(data, port=8102), data):
            with self.subTest(registered=registered):
                result, _ = await self._start(
                    data, add_ok=False, lookup_results=[None, None, registered])
                if registered == data:
                    self.assertEqual(result, {"id": "child1", "pid": 321})
                else:
                    self.assertIs(result, False)
                    self.srv.postJson.assert_not_awaited()

    @gen_test
    async def test_stored_config_can_be_started_by_id_only(self):
        stored = _make_config(id="child2", port=8102, parent="admin")._asdict()
        rt, open_mock = await self._start({"id": "child2"}, stored=stored)
        self.assertEqual(rt, {"id": "child2", "pid": 321})
        open_mock.assert_called_once()
        self.srv.addValue.assert_not_called()

    @gen_test
    async def test_non_root_service_passes_the_root_proxy_address_to_children(self):
        self.srv._config = _make_config(id="admin2", parent="admin")
        config = _make_config(id="child", parent="admin2", port=8102)
        root_addr = "https://example.com:8000"
        with mock.patch.dict(os.environ, {"XSPAWNER_PARENT_ADDR": root_addr}):
            rt, open_mock = await self._start({"id": "child"}, stored=config._asdict())
        self.assertEqual(rt, {"id": "child", "pid": 321})
        open_mock.assert_called_once_with(config, root_addr)

    @gen_test
    async def test_invalid_config_is_rejected(self):
        for overrides in (
            {"app": "administrator.encryption"},
            {"app": "a-b"},
            {"port": 0},
            {"port": 70000},
            {"port": 8000},
        ):
            fields = {"id": "child3", "port": 8103}
            fields.update(overrides)
            data = _make_config(**fields)._asdict()
            rt, open_mock = await self._start(data)
            self.assertFalse(rt, overrides)
            open_mock.assert_not_called()

    @gen_test
    async def test_refuses_self(self):
        rt, open_mock = await self._start({"id": "admin"})
        self.assertFalse(rt)
        open_mock.assert_not_called()

    @gen_test
    async def test_ready_response_without_pid(self):
        # /get_info 结果没有 pid 时不应崩溃，pid 返回 None
        data = _make_config(id="child4", port=8104)._asdict()
        rt, _ = await self._start(data, ready_return={"id": "child4"})
        self.assertEqual(rt, {"id": "child4", "pid": None})

    @gen_test
    async def test_grandchildren_unreachable_is_tolerated(self):
        # 子服务 HTTP 不可达：本服务已启动成功，不能整体判失败
        data = _make_config(id="child5", port=8105)._asdict()
        rt, open_mock = await self._start(
            data, post_json_side_effect=Exception("boom"))
        self.assertIsInstance(rt, dict)
        self.assertEqual(rt["id"], "child5")
        self.assertNotIn("children_failed", rt)
        open_mock.assert_called_once()

    @gen_test
    async def test_grandchild_failure_is_tolerated(self):
        data = _make_config(id="child6", port=8106)._asdict()
        rt, _ = await self._start(
            data, post_json_side_effect=[["gc1"], False])
        self.assertEqual(rt, {"id": "child6", "pid": 321})

    @gen_test
    async def test_grandchildren_started(self):
        data = _make_config(id="child7", port=8107)._asdict()
        rt, _ = await self._start(
            data, post_json_side_effect=[["gc1"], {"id": "gc1"}])
        self.assertNotIn("children_failed", rt)

    @gen_test
    async def test_waits_with_ready_timeout(self):
        data = _make_config(id="child8", port=8108)._asdict()
        self.srv.addValue = mock.AsyncMock(return_value=True)
        self.srv.postJson = mock.AsyncMock(return_value=None)
        ready = mock.AsyncMock(return_value={"id": "child8", "pid": 321})
        self.srv._wait_http_ready = ready
        with mock.patch.object(xs, "open_service", return_value=True), \
                mock.patch.object(xs.tornado.gen, "sleep", new=mock.AsyncMock()):
            rt = await self.srv._start_child(None, data)
        ready.assert_awaited_once()
        self.assertEqual(
            ready.call_args.kwargs.get("timeout"), xs.SERVICE_READY_TIMEOUT)
        self.assertEqual(rt, {"id": "child8", "pid": 321})

    @gen_test
    async def test_new_child_timeout_cleans_up_systemd_units(self):
        data = _make_config(id="child", port=8100)._asdict()
        self.srv._wait_http_ready = mock.AsyncMock(return_value=None)
        self.srv.addValue = mock.AsyncMock()
        with mock.patch.object(xs, "open_service", return_value=True), \
                mock.patch.object(xs, "close_service", return_value=True) as close:
            self.assertFalse(await self.srv._start_child(None, data))
        close.assert_called_once_with("child")
        self.srv.addValue.assert_not_awaited()

    @gen_test
    async def test_new_child_with_failed_cleanup_is_registered_for_retry(self):
        data = _make_config(id="child", port=8100)._asdict()
        self.srv._wait_http_ready = mock.AsyncMock(return_value=None)
        self.srv.addValue = mock.AsyncMock(return_value=True)
        with mock.patch.object(xs, "open_service", return_value=True), \
                mock.patch.object(xs, "close_service", return_value=False) as close:
            self.assertFalse(await self.srv._start_child(None, data))
        close.assert_called_once_with("child")
        self.srv.addValue.assert_awaited_once()
        _, value, agg = self.srv.addValue.await_args.args
        self.assertEqual((value["id"], value["parent"], agg), ("child", "admin", xs.CHILDREN_AGG))

    @gen_test
    async def test_registered_child_timeout_preserves_its_units(self):
        value = _make_config(id="child", parent="admin", port=8100)._asdict()
        self.srv.getValues.return_value = {"child-row": value}
        self.srv._wait_http_ready = mock.AsyncMock(return_value=None)
        with mock.patch.object(xs, "open_service", return_value=True), \
                mock.patch.object(xs, "close_service") as close:
            self.assertFalse(await self.srv._start_child(None, {"id": "child"}))
        close.assert_not_called()

    @gen_test
    async def test_rejects_second_start_while_first_is_waiting_for_readiness(self):
        data = _make_config(id="child", port=8100)._asdict()
        waiting = asyncio.Event()
        finish = asyncio.Event()

        async def wait_for_ready(*args, **kwargs):
            waiting.set()
            await finish.wait()
            return None

        self.srv._wait_http_ready = wait_for_ready
        with mock.patch.object(xs, "open_service", return_value=True) as open_mock, \
                mock.patch.object(xs, "close_service", return_value=True) as close:
            first = asyncio.create_task(self.srv._start_child(None, data))
            await waiting.wait()
            try:
                self.assertFalse(await self.srv._start_child(None, data))
                close.assert_not_called()
            finally:
                finish.set()
                self.assertFalse(await first)
        open_mock.assert_called_once()
        close.assert_called_once_with("child")

    @gen_test
    async def test_stop_child_rejects_invalid_id(self):
        rt = await self.srv._stop_child(None, {"id": "../evil"})
        self.assertFalse(rt)
        self.srv.getValues.assert_not_called()

    @gen_test
    async def test_stop_child_rejects_targets_outside_its_registrations(self):
        self.srv.getValues.return_value = {
            "other-parent": _make_config(id="other", parent="branch", port=8102)._asdict(),
        }
        with mock.patch.object(xs, "get_service_status") as status, \
                mock.patch.object(xs, "close_service") as close:
            for child_id in ("other", "unknown"):
                with self.subTest(child_id=child_id):
                    self.assertFalse(await self.srv._stop_child(None, {"id": child_id}))
        status.assert_not_called()
        close.assert_not_called()

    @gen_test
    async def test_stop_child_deletes_uuid_key(self):
        value = _make_config(id="child", port=8102, parent="admin")._asdict()
        key = "805daa86-9e37-4cb9-8280-684a00cc1c13"
        self.srv.getValues.return_value = {key: value}
        self.srv.postJson = mock.AsyncMock(return_value=[])
        self.srv.delValue = mock.AsyncMock(return_value=True)
        with mock.patch.object(xs, "close_service", return_value=True) as close, \
                mock.patch.object(xs, "get_service_status", return_value={}):
            result = await self.srv._stop_child(None, {"id": "child"})
        self.assertEqual(result["id"], "child")
        close.assert_called_once_with("child")
        self.srv.delValue.assert_awaited_once_with(key)


@unittest.skipIf(xs is None, SKIP_REASON)
class DeployChildValidationTests(AsyncTestCase):
    def setUp(self):
        super().setUp()
        self.srv = _bare_server()
        self.srv._ioloop = self.io_loop
        self.srv._install_app = mock.AsyncMock(return_value=True)
        self.srv.getValues = mock.AsyncMock(return_value={})
        self.srv.addValue = mock.AsyncMock(return_value=True)
        self.srv.delValue = mock.AsyncMock(return_value=True)
        self.srv.postJson = mock.AsyncMock(return_value=[])

    @gen_test
    async def test_rejects_invalid_id(self):
        rt = await self.srv._deploy_child(
            None, b"x=1", "ok.py", {"id": "../evil", "port": "9000"})
        self.assertFalse(rt)
        self.srv._install_app.assert_not_called()

    @gen_test
    async def test_rejects_invalid_port(self):
        rt = await self.srv._deploy_child(
            None, b"x=1", "ok.py", {"id": "child", "port": "70000"})
        self.assertFalse(rt)
        self.srv._install_app.assert_not_called()

    @gen_test
    async def test_rejects_invalid_app_file_name(self):
        rt = await self.srv._deploy_child(
            None, b"x=1", "bad-name.py", {"id": "child", "port": "9000"})
        self.assertFalse(rt)
        self.srv._install_app.assert_not_called()

    @gen_test
    async def test_rejects_existing_logical_id_from_children_group(self):
        self.srv.getValues.return_value = {
            "child-row": _make_config(id="child", parent="admin")._asdict(),
        }
        rt = await self.srv._deploy_child(
            None, b"x=1", "ok.py", {"id": "child", "port": "9000"})
        self.assertFalse(rt)
        self.srv.getValues.assert_awaited_once_with(agg="Children")
        self.srv._install_app.assert_not_awaited()

    @gen_test
    async def test_cleanup_when_start_raises(self):
        with mock.patch.object(xs, "open_service", side_effect=OSError("systemd unavailable")):
            rt = await self.srv._deploy_child(
                None, b"x=1", "ok.py", {"id": "child", "port": "9000"})
        self.assertFalse(rt)
        self.srv.delValue.assert_awaited_once_with(self.srv.addValue.await_args.args[0])

    @gen_test
    async def test_dependency_failure_prevents_registration_and_start(self):
        self.srv._install_app.side_effect = xs.AppDependencyError("pip failed")
        self.srv._start_child = mock.AsyncMock()
        data = {"id": "child", "port": "9000"}
        rt = await self.srv._deploy_child(None, b"x=1", "ok.py", data)
        self.assertFalse(rt)
        self.srv._install_app.assert_awaited_once_with(
            b"x=1", "ok.py", data, validate=True, install_dependencies=True)
        self.srv.addValue.assert_not_called()
        self.srv._start_child.assert_not_called()

    @gen_test
    async def test_cleanup_when_start_returns_false(self):
        with mock.patch.object(xs, "open_service", return_value=False), \
                mock.patch.object(xs, "close_service") as close:
            rt = await self.srv._deploy_child(
                None, b"x=1", "ok.py", {"id": "child", "port": "9000"})
        self.assertFalse(rt)
        self.srv.delValue.assert_awaited_once_with(self.srv.addValue.await_args.args[0])
        close.assert_not_called()

    @gen_test
    async def test_deploy_timeout_removes_registration_only_after_systemd_cleanup(self):
        self.srv._wait_http_ready = mock.AsyncMock(return_value=None)
        for cleaned in (True, False):
            with self.subTest(cleaned=cleaned):
                self.srv.delValue.reset_mock()
                with mock.patch.object(xs, "open_service", return_value=True), \
                        mock.patch.object(xs, "close_service", return_value=cleaned) as close:
                    rt = await self.srv._deploy_child(
                        None, b"x=1", "ok.py", {"id": "child", "port": "9000"})
                self.assertFalse(rt)
                close.assert_called_once_with("child")
                if cleaned:
                    self.srv.delValue.assert_awaited_once_with(self.srv.addValue.await_args.args[0])
                else:
                    self.srv.delValue.assert_not_awaited()

    @gen_test
    async def test_no_cleanup_on_success(self):
        self.srv._config = _make_config(
            access="0.0.0.0", ssl=True, certfile="root.crt", keyfile="root.key",
        )
        self.srv._scheme = "https"
        self.srv._wait_http_ready = mock.AsyncMock(return_value={"id": "child", "pid": 1})
        with mock.patch.object(xs, "open_service", return_value=True):
            rt = await self.srv._deploy_child(
                None, b"x=1", "ok.py", {"id": "child", "port": "9000"})
        self.assertTrue(rt)
        value = self.srv.addValue.await_args.args[1]
        self.assertEqual(value, _make_config(
            id="child", app="ok", host="127.0.0.1", port=9000, parent="admin",
        )._asdict())
        self.srv.delValue.assert_not_awaited()


@unittest.skipIf(xs is None, SKIP_REASON)
class AppOpsTests(AsyncTestCase):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.mkdtemp()
        self.old_cwd = os.getcwd()
        self.apps = os.path.join(self.tmp, "apps")
        for module in (xs, validation):
            patcher = mock.patch.object(module, "APP_DIR", self.apps)
            patcher.start()
            self.addCleanup(patcher.stop)
        os.makedirs(os.path.join(self.apps, "administrator"))
        with open(os.path.join(self.apps, "administrator", "encryption.py"), "w", newline="\n") as f:
            f.write("# admin\n")
        os.makedirs(os.path.join(self.apps, "bar"))
        with open(os.path.join(self.apps, "bar", "bar.py"), "w", newline="\n") as f:
            f.write("# bar\n")
        with open(os.path.join(self.apps, "foo.py"), "w", newline="\n") as f:
            f.write("# foo\n")
        os.chdir(self.tmp)
        self.srv = _bare_server()

    def tearDown(self):
        os.chdir(self.old_cwd)
        shutil.rmtree(self.tmp, ignore_errors=True)
        super().tearDown()

    @gen_test
    async def test_clean_rejects_root_names(self):
        for bad in (".", "..", ".administrator", "administrator.encryption",
                    "administrator", "spawner", "a/b"):
            rt = await self.srv._clean_app(None, {"app": bad})
            self.assertFalse(rt, bad)
        self.assertTrue(os.path.isdir(os.path.join(self.apps, "administrator")))
        self.assertTrue(os.path.isfile(os.path.join(
            self.apps, "administrator", "encryption.py")))

    @gen_test
    async def test_clean_removes_app_package(self):
        rt = await self.srv._clean_app(None, {"app": "bar"})
        self.assertTrue(rt)
        self.assertFalse(os.path.exists(os.path.join(self.apps, "bar")))

    @gen_test
    async def test_clean_removes_app_module(self):
        rt = await self.srv._clean_app(None, {"app": "foo"})
        self.assertTrue(rt)
        self.assertFalse(os.path.exists(os.path.join(self.apps, "foo.py")))

    @gen_test
    async def test_download_rejects_invalid_name(self):
        rt = await self.srv._download_app(None, {"app": "."})
        self.assertFalse(rt)

    @gen_test
    async def test_download_module(self):
        rt = await self.srv._download_app(None, {"app": "foo"})
        self.assertIsInstance(rt, tuple)
        self.assertEqual(rt[1], "foo.py")
        self.assertEqual(rt[0], b"# foo\n")

    @gen_test
    async def test_download_package(self):
        rt = await self.srv._download_app(None, {"app": "bar"})
        self.assertIsInstance(rt, tuple)
        self.assertEqual(rt[1], "bar.zip")
        with zipfile.ZipFile(io.BytesIO(rt[0])) as zipf:
            self.assertIn("bar/bar.py", zipf.namelist())
        # 临时 zip 不应残留
        self.assertFalse(os.path.exists(os.path.join(self.apps, "bar.zip")))

    @gen_test
    async def test_upload_rejects_unsupported_or_bad_names(self):
        for fname in ("evil.txt", "a-b.py", "..py", ".py", "__init__.py"):
            rt = await self.srv._upload_app(None, b"x=1", fname, {})
            self.assertFalse(rt, fname)

    @gen_test
    async def test_upload_module_becomes_package(self):
        rt = await self.srv._upload_app(None, b"print(1)\n", "OK.PY", {})
        self.assertTrue(rt)
        self.assertTrue(os.path.isfile(
            os.path.join(self.apps, "OK", "__init__.py")))
        with open(os.path.join(self.apps, "OK", "OK.py"), "rb") as source:
            self.assertEqual(source.read(), b"print(1)\n")
        self.assertFalse(os.path.exists(
            os.path.join(self.apps, "OK.py")))

    @gen_test
    async def test_upload_rejects_zip_traversal(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zipf:
            zipf.writestr("../evil.py", "print(1)\n")
        rt = await self.srv._upload_app(None, buf.getvalue(), "pkg.zip", {})
        self.assertFalse(rt)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "evil.py")))

    @gen_test
    async def test_upload_rejects_zip_overwriting_other_app(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zipf:
            zipf.writestr("administrator/administrator.py", "print('pwn')\n")
        rt = await self.srv._upload_app(None, buf.getvalue(), "foo.zip", {})
        self.assertFalse(rt)
        self.assertFalse(os.path.exists(os.path.join(
            self.apps, "administrator", "administrator.py")))

    @gen_test
    async def test_upload_accepts_matching_package_zip(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zipf:
            zipf.writestr("pkg2/__init__.py", "# pkg2\n")
            zipf.writestr("pkg2/pkg2.py", "# pkg2\n")
        rt = await self.srv._upload_app(None, buf.getvalue(), "pkg2.zip", {})
        self.assertTrue(rt)
        self.assertTrue(os.path.isfile(os.path.join(self.apps, "pkg2", "pkg2.py")))
        self.assertTrue(os.path.isfile(os.path.join(self.apps, "pkg2", "__init__.py")))


if __name__ == "__main__":
    unittest.main(verbosity=2)
