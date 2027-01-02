#!/usr/bin/python3
# -*- coding: utf-8 -*-
# Copyright © 2025 Song Feng.

"""上传应用统一转换为同名包目录的测试。"""

import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from datetime import timedelta
from unittest import mock

import xspawner.xspawner as xs
import xspawner.misc as misc
import xspawner.validation as validation
from pywebio.session.coroutinebased import CoroutineBasedSession
from tornado.gen import with_timeout
from tornado.locks import Event
from tornado.testing import AsyncTestCase, gen_test
from tornado.util import TimeoutError

from xspawner import administrator as admin


class _NullLogger:
    def __getattr__(self, name):
        return lambda *args, **kwargs: None


def _administrator():
    srv = object.__new__(admin.Administrator)
    srv._logger = _NullLogger()
    srv._config = xs.Config(id="admin", app="administrator", host="localhost",
                            port=8000, access="127.0.0.1", parent="", log=True,
                            severity="info", ssl=False, certfile="", keyfile="", additional="")
    return srv


def _zip_demo(source):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("demo/__init__.py", source)
    return buf.getvalue()


class UploadPackageTests(AsyncTestCase):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.mkdtemp(prefix="xspawner-upload-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        patches = [
            mock.patch.object(xs, "APP_DIR", self.tmp),
            mock.patch.object(validation, "APP_DIR", self.tmp),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.srv = object.__new__(xs.Manager)
        self.srv._logger = _NullLogger()

    @gen_test
    async def test_py_becomes_package_and_overwrites_old(self):
        old_module = os.path.join(self.tmp, "demo.py")
        with open(old_module, "wb") as f:
            f.write(b"old module")
        old_pkg = os.path.join(self.tmp, "demo")
        os.makedirs(old_pkg)
        with open(os.path.join(old_pkg, "old.py"), "wb") as f:
            f.write(b"old file")
        nested = os.path.join(old_pkg, "nested")
        os.makedirs(nested)
        with open(os.path.join(nested, "keep.txt"), "wb") as f:
            f.write(b"stale")

        source = (
            b"from xspawner.xspawner import Manager\n"
            b"__all__ = []\n"
            b"class _Demo(Manager):\n    pass\n"
        )
        with mock.patch.object(misc, "APP_DIR", self.tmp), mock.patch.dict(sys.modules):
            sys.modules.pop(misc.APP_PKG, None)
            ok = await self.srv._install_app(
                source, "demo.py", {}, validate=True, expected_class="_Demo")
            self.assertTrue(ok)
            archive = io.BytesIO()
            with zipfile.ZipFile(archive, "w") as package:
                for filename in ("demo.py", "__init__.py"):
                    package.write(os.path.join(old_pkg, filename), "demo/" + filename)
            self.assertTrue(await self.srv._install_app(
                archive.getvalue(), "demo.zip", {}, validate=True,
                expected_class="_Demo"))
            cls = xs._app_class_available("demo")
            self.assertEqual(cls.__module__, misc.APP_PKG + ".demo.demo")
            self.assertEqual(sys.modules[misc.service_module_name("demo")].__all__, [])

        self.assertTrue(os.path.isfile(os.path.join(old_pkg, "__init__.py")))
        with open(os.path.join(old_pkg, "demo.py"), "rb") as f:
            self.assertEqual(f.read(), source)
        self.assertFalse(os.path.exists(old_module))
        self.assertFalse(os.path.exists(os.path.join(old_pkg, "old.py")))
        self.assertFalse(os.path.exists(os.path.join(nested, "keep.txt")))

    @gen_test
    async def test_zip_overwrites_package(self):
        pkg = os.path.join(self.tmp, "demo")
        os.makedirs(pkg)
        with open(os.path.join(pkg, "old.py"), "wb") as f:
            f.write(b"old")

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("demo/__init__.py", "class Demo: pass\n")
            z.writestr("demo/helper.py", "VALUE = 1\n")

        ok = await self.srv._upload_app(
            None, buf.getvalue(), "demo.zip", {})

        self.assertTrue(ok)
        with open(os.path.join(pkg, "__init__.py"), "r") as f:
            self.assertIn("class Demo", f.read())
        self.assertFalse(os.path.exists(os.path.join(pkg, "old.py")))

    @gen_test
    async def test_zip_without_init_is_rejected(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("demo/module.py", "class Demo: pass\n")
        old = os.path.join(self.tmp, "demo.py")
        with open(old, "wb") as f:
            f.write(b"old")

        ok = await self.srv._upload_app(
            None, buf.getvalue(), "demo.zip", {})

        self.assertFalse(ok)
        self.assertTrue(os.path.exists(old))

    @gen_test
    async def test_zip_broken_init_is_normalized(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("demo/__init__.py",
                       "from .missing import Manager\n")
            z.writestr("demo/impl.py",
                       "class Demo(Manager):\n    pass\n")

        ok = await self.srv._upload_app(
            None, buf.getvalue(), "demo.zip", {})

        self.assertTrue(ok)
        with open(os.path.join(self.tmp, "demo", "__init__.py")) as f:
            init = f.read()
        self.assertIn("from .impl import Demo", init)

    @gen_test
    async def test_create_installs_metadata_before_importing_app(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("demo/__init__.py",
                       '# /// script\n# dependencies = ["requests>=2"]\n# ///\n')
            z.writestr("demo/impl.py",
                       '# /// script\n# dependencies = ["click[extra]>=8", "requests>=2"]\n# ///\n'
                       'class Demo(Manager):\n    pass\n')

        with mock.patch.object(xs.subprocess, "run") as pip:
            def find_class(stem):
                pip.assert_called_once()
                return type("Demo", (), {})

            with mock.patch.object(xs, "_app_class_available", side_effect=find_class):
                ok = await self.srv._install_app(
                    buf.getvalue(), "demo.zip", {}, validate=True, install_dependencies=True)

        self.assertTrue(ok)
        self.assertEqual(pip.call_args.args[0], [
            xs.sys.executable, "-m", "pip", "install", "--no-input", "--",
            "requests>=2", "click[extra]>=8",
        ])

    @gen_test
    async def test_start_page_installs_renamed_zip_under_its_package_name(self):
        srv = _administrator()
        srv._config = srv._config._replace(
            access="0.0.0.0", ssl=True, certfile="root.crt", keyfile="root.key",
        )
        srv._scheme = "https"
        srv.getChildConfig = mock.AsyncMock(return_value=None)
        srv._start_child = mock.AsyncMock(return_value=True)
        srv._test_child = mock.AsyncMock(return_value=True)
        form = {
            "id": "child", "port": 8001, "severity": "info",
            "source": {"filename": "发布包 (1).ZIP", "content": _zip_demo("class Demo: pass\n")},
        }
        demo_class = type("Demo", (), {"__module__": "xspawner_apps.demo"})
        with mock.patch.multiple(admin, set_env=mock.DEFAULT, put_html=mock.DEFAULT,
                                 put_info=mock.DEFAULT, put_error=mock.DEFAULT,
                                 put_success=mock.DEFAULT, input=mock.DEFAULT,
                                 select=mock.DEFAULT, textarea=mock.DEFAULT,
                                 file_upload=mock.DEFAULT, input_group=mock.AsyncMock(return_value=form)) as ui, \
                mock.patch.object(admin, "is_port_used", return_value=False), \
                mock.patch.object(admin, "_get_app_class", return_value=demo_class) as load_class, \
                mock.patch.object(admin.Tortoise, "init_models"), \
                mock.patch.object(xs, "_app_class_available", return_value=demo_class), \
                mock.patch.dict(os.environ):
            await xs.UiHandler.path_map["/start"](srv)

        srv.getChildConfig.assert_awaited_once_with("child")
        load_class.assert_called_once_with("demo")
        child = srv._start_child.await_args.args[1]
        self.assertEqual(child["app"], "demo")
        self.assertEqual(
            (child["host"], child["access"], child["ssl"], child["certfile"], child["keyfile"]),
            ("127.0.0.1", "127.0.0.1", False, "", ""),
        )
        self.assertEqual(set(child), set(xs.Config._fields))
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, "demo", "__init__.py")))
        ui["put_error"].assert_not_called()
        ui["put_success"].assert_called_once()
        self.assertTrue(ui["put_info"].called)

    async def run_upgrade_session(self, srv, form):
        done = Event()

        async def target():
            await xs.UiHandler.path_map["/upgrade"](srv)
            done.set()

        with mock.patch.multiple(admin, set_env=mock.DEFAULT, put_html=mock.DEFAULT,
                                 put_info=mock.DEFAULT, put_error=mock.DEFAULT,
                                 put_success=mock.DEFAULT, select=mock.DEFAULT,
                                 file_upload=mock.DEFAULT,
                                 input_group=mock.AsyncMock(return_value=form)) as ui:
            session = CoroutineBasedSession(target, {})
            try:
                await with_timeout(timedelta(seconds=3), done.wait())
            finally:
                if not session.closed():
                    session.close()
        return ui

    def upgrade_service_fixture(self):
        srv = _administrator()
        srv._scheme = "http"
        srv._ioloop = self.io_loop
        child = srv._config._replace(id="child", parent="admin", app="demo", port=8001)
        srv.getValues = mock.AsyncMock(return_value={"child-row": child._asdict()})
        return srv

    async def run_upgrade_page(self, pip_error=None, zip_filename=None):
        srv = self.upgrade_service_fixture()
        srv.postJson = mock.AsyncMock(return_value={"class": "Demo"})
        srv._upgrade_child = mock.AsyncMock(return_value={"pid": 123})
        uploaded = b'# /// script\n# dependencies = ["pysmb"]\n# ///\nclass Demo: pass\n'
        if zip_filename is not None:
            uploaded = _zip_demo(uploaded)
        form = {"id": "child", "source": {"filename": zip_filename or "demo.py", "content": uploaded}}
        with mock.patch.object(xs.subprocess, "run", side_effect=pip_error) as pip, \
                mock.patch.object(xs, "_app_class_available", return_value=type("Demo", (), {})):
            ui = await self.run_upgrade_session(srv, form)
        self.assertEqual(pip.call_args.args[0], [
            xs.sys.executable, "-m", "pip", "install", "--no-input", "--", "pysmb"])
        return srv, ui

    @gen_test
    async def test_upgrade_page_installs_new_requirement(self):
        srv, ui = await self.run_upgrade_page()
        srv._upgrade_child.assert_awaited_once_with(None, {"id": "child"})
        pkg = os.path.join(self.tmp, "demo")
        self.assertEqual(set(os.listdir(pkg)), {"__init__.py", "demo.py"})
        ui["put_success"].assert_called_once()

    @gen_test
    async def test_upgrade_page_installs_renamed_zip(self):
        srv, ui = await self.run_upgrade_page(zip_filename="发布包 (2).zip")
        srv._upgrade_child.assert_awaited_once_with(None, {"id": "child"})
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, "demo", "__init__.py")))
        ui["put_error"].assert_not_called()
        ui["put_success"].assert_called_once()

    @gen_test
    async def test_upgrade_page_retries_a_timed_out_probe_and_reports_new_pid(self):
        srv = self.upgrade_service_fixture()
        srv._install_app = mock.AsyncMock(return_value=True)
        srv.postJson = mock.AsyncMock(side_effect=[
            {"class": "Demo"},
            TimeoutError(),
            {"id": "child", "pid": 101},
            {"id": "child", "pid": 202},
        ])
        form = {"id": "child", "source": {"filename": "demo.py", "content": b"class Demo: pass\n"}}
        with mock.patch.object(xs, "upgrade_service", return_value=True) as restart, \
                mock.patch.object(xs, "get_service_status",
                                  return_value={"ActiveState": "active", "MainPID": "101"}):
            ui = await self.run_upgrade_session(srv, form)

        restart.assert_called_once()
        self.assertEqual(srv.postJson.await_count, 4)
        ui["put_error"].assert_not_called()
        ui["put_success"].assert_called_once_with("服务 child 更新成功，新进程 PID: 202。")

    @gen_test
    async def test_upgrade_page_reports_restart_exception(self):
        srv = self.upgrade_service_fixture()
        srv._install_app = mock.AsyncMock(return_value=True)
        srv.postJson = mock.AsyncMock(return_value={"class": "Demo"})
        form = {"id": "child", "source": {"filename": "demo.py", "content": b"class Demo: pass\n"}}
        with mock.patch.object(xs, "upgrade_service", side_effect=OSError("restart failed")), \
                mock.patch.object(xs, "get_service_status", return_value={}):
            ui = await self.run_upgrade_session(srv, form)

        ui["put_error"].assert_called_once_with("更新失败: OSError: restart failed")
        ui["put_success"].assert_not_called()

    def test_zip_upload_requires_zip_extension(self):
        content = _zip_demo("class Demo: pass\n")
        for filename in ("发布包", "发布包.txt", "发布包.py"):
            with self.subTest(filename=filename), self.assertRaisesRegex(ValueError, r"\.zip"):
                admin._get_app_upload_target({"filename": filename, "content": content})

    def test_zip_extension_requires_zip_content(self):
        with self.assertRaisesRegex(ValueError, "有效的 ZIP"):
            admin._get_app_upload_target({"filename": "发布包.zip", "content": b"class Demo: pass\n"})

    @gen_test
    async def test_upgrade_page_keeps_service_running_on_dependency_failure(self):
        pkg = os.path.join(self.tmp, "demo")
        os.mkdir(pkg)
        init = os.path.join(pkg, "__init__.py")
        with open(init, "wb") as source:
            source.write(b"# original")
        failure = subprocess.CalledProcessError(1, ["pip"], stderr="offline")
        srv, ui = await self.run_upgrade_page(failure)
        srv._upgrade_child.assert_not_awaited()
        self.assertIn("offline", ui["put_error"].call_args.args[0])
        with open(init, "rb") as source:
            self.assertEqual(source.read(), b"# original")

    @gen_test
    async def test_pip_failure_preserves_existing_app(self):
        pkg = os.path.join(self.tmp, "demo")
        os.makedirs(pkg)
        init = os.path.join(pkg, "__init__.py")
        with open(init, "wb") as source:
            source.write(b"# old app\n")

        uploaded = b'# /// script\n# dependencies = ["does-not-exist"]\n# ///\n'
        failure = subprocess.CalledProcessError(1, ["pip"], stderr="No matching distribution")
        with mock.patch.object(xs.subprocess, "run", side_effect=failure), \
                mock.patch.object(xs, "_app_class_available") as find_class:
            with self.assertRaisesRegex(xs.AppDependencyError, "No matching distribution"):
                await self.srv._install_app(
                    uploaded, "demo.py", {}, validate=True, install_dependencies=True)

        find_class.assert_not_called()
        with open(init, "rb") as source:
            self.assertEqual(source.read(), b"# old app\n")
        self.assertEqual(os.listdir(self.tmp), ["demo"])

    @gen_test
    async def test_invalid_metadata_stops_creation_before_pip(self):
        uploaded = b'# /// script\n# dependencies = ["package=>1"]\n# ///\n'
        with mock.patch.object(xs.subprocess, "run") as pip:
            with self.assertRaisesRegex(xs.AppDependencyError, r"demo\.py"):
                await self.srv._install_app(
                    uploaded, "demo.py", {}, validate=True, install_dependencies=True)
        pip.assert_not_called()
        self.assertEqual(os.listdir(self.tmp), [])

    @gen_test
    async def test_expected_class_mismatch_restores_old(self):
        pkg = os.path.join(self.tmp, "demo")
        os.makedirs(pkg)
        with open(os.path.join(pkg, "__init__.py"), "w") as f:
            f.write("old package\n")

        new_cls = type("NewClass", (), {})
        with mock.patch.object(
                xs, "_app_class_available", return_value=new_cls):
            ok = await self.srv._install_app(
                b"class NewClass: pass\n", "demo.py", {},
                validate=True, expected_class="OldClass")

        self.assertFalse(ok)
        with open(os.path.join(pkg, "__init__.py")) as f:
            self.assertEqual(f.read(), "old package\n")

    @gen_test
    async def test_backup_directory_failure_preserves_existing_app(self):
        package = os.path.join(self.tmp, "demo")
        os.mkdir(package)
        old_file = os.path.join(package, "__init__.py")
        with open(old_file, "w") as source:
            source.write("# original package")

        make_temp_dir = tempfile.mkdtemp

        def fail_backup(*args, **kwargs):
            if kwargs.get("prefix") == ".xspawner-old-":
                raise OSError("backup directory unavailable")
            return make_temp_dir(*args, **kwargs)

        with mock.patch.object(tempfile, "mkdtemp", side_effect=fail_backup):
            installed = await self.srv._install_app(b"# incoming app", "demo.py", {}, validate=True)

        self.assertFalse(installed)
        with open(old_file) as source:
            self.assertEqual(source.read(), "# original package")
        self.assertEqual(os.listdir(self.tmp), ["demo"])

    @gen_test
    async def test_partial_backup_failure_restores_moved_package_and_preserves_module(self):
        package = os.path.join(self.tmp, "demo")
        os.mkdir(package)
        old_file = os.path.join(package, "__init__.py")
        old_module = os.path.join(self.tmp, "demo.py")
        with open(old_file, "w") as source:
            source.write("# original package")
        with open(old_module, "w") as source:
            source.write("# original standalone module")

        replace = os.replace

        def fail_module_backup(src, dst):
            if src == old_module:
                raise OSError("standalone module could not be moved")
            return replace(src, dst)

        with mock.patch.object(os, "replace", side_effect=fail_module_backup):
            installed = await self.srv._install_app(b"# incoming app", "demo.py", {}, validate=True)

        self.assertFalse(installed)
        with open(old_file) as source:
            self.assertEqual(source.read(), "# original package")
        with open(old_module) as source:
            self.assertEqual(source.read(), "# original standalone module")
        self.assertCountEqual(os.listdir(self.tmp), ["demo", "demo.py"])

    @gen_test
    async def test_failed_restore_retains_original_in_backup_directory(self):
        package = os.path.join(self.tmp, "demo")
        os.mkdir(package)
        with open(os.path.join(package, "__init__.py"), "w") as source:
            source.write("# original package")

        replace = os.replace

        def fail_restore(src, dst):
            if os.path.basename(os.path.dirname(src)).startswith(".xspawner-old-"):
                raise OSError("could not restore package")
            return replace(src, dst)

        with mock.patch.object(os, "replace", side_effect=fail_restore), \
                mock.patch.object(xs, "_app_class_available", return_value=None):
            installed = await self.srv._install_app(b"# invalid app", "demo.py", {}, validate=True)

        self.assertFalse(installed)
        backup, = os.listdir(self.tmp)
        self.assertTrue(backup.startswith(".xspawner-old-"))
        with open(os.path.join(self.tmp, backup, "demo", "__init__.py")) as source:
            self.assertEqual(source.read(), "# original package")


if __name__ == "__main__":
    unittest.main(verbosity=2)
