# -*- coding: utf-8 -*-
# Copyright © 2025 Song Feng.

##############################################################################
# Libraries
##############################################################################

# Standard Libraries
import time
import os
import sys
import subprocess
import tokenize
import json
import psutil
import importlib
import inspect
import math
import ast
import traceback
import datetime
from contextlib import ExitStack
from collections import OrderedDict, deque
import functools
import zipfile
import uuid
import signal
import socket
import unittest
import shutil
import io
import tempfile
import re
from urllib.parse import quote, urlparse
import ipaddress
from asyncio import CancelledError, create_task
from typing import Optional, Type

# Third Libraries
import tornado.ioloop
import tornado.iostream
import tornado.gen
import tornado.queues
import tornado.concurrent
import tornado.web
import tornado.escape
import tornado.locks
import tornado.httpserver
import tornado.httpclient
import tornado.http1connection
import tornado.httputil
import tornado.tcpclient
import tornado.websocket
import pywebio.platform.tornado

# Self Libraries
from xspawner import __version__
from xspawner.log import Log # NOQA
from xspawner.constants import (
    ADMINISTRATOR, CHILDREN_AGG, Config, LOCAL_DB_URL, LOG_FILE, LOOPBACK_HOST,
    APP_DIR, RES_DIR_TEMP,
    local_service_config,
)
from xspawner.store import open_database, config_to_dict, value_to_config, is_config_data, set_store_table, Store #NOQA
from xspawner.store import set_store_logger
from xspawner.store import get_service_values, get_sqlite_change_counters, list_tables
from xspawner.service import open_service, close_service, get_service_status, upgrade_service # NOQA
from xspawner.service import SERVICE_DIR, get_local_url, unit_name
from xspawner.misc import getSSLContext, zip_folder, make_multipart_request, parse_reply, get_file_type, is_module_available, is_port_used, getWorkDir, get_similar_cls # NOQA
from xspawner.misc import service_module_name
from xspawner.validation import ( # NOQA
    RESERVED_APP_NAMES, is_valid_app_name, is_valid_child_app_name, is_valid_port,
    is_valid_service_id, app_realpath,
)


##############################################################################
# Timeouts
##############################################################################

# 子服务就绪等待上限（秒）：_start_child / upgrade 通过 /get_info 判断就绪。
# socket activation 下端口在应用启动前就已监听，不能再用端口连通性判断。
SERVICE_READY_TIMEOUT = 120

# 服务间 HTTP 调用超时（秒）：必须 >= SERVICE_READY_TIMEOUT，并预留
# 子服务继续启动其孙服务的时间，否则父服务会先于子服务超时。
HTTP_REQUEST_TIMEOUT = 300

# 外部请求等待后台任务完成的上限（秒）：必须 >= HTTP_REQUEST_TIMEOUT。
API_WAIT_TIMEOUT = 360

# 子服务巡检间隔、清理阈值与单次探测超时。间隔小于等于 0 时禁用巡检。
CHILD_REAP_INTERVAL = int(os.environ.get("XSPAWNER_CHILD_REAP_INTERVAL", "60"))
CHILD_DEAD_THRESHOLD = int(os.environ.get("XSPAWNER_CHILD_DEAD_THRESHOLD", "3"))
CHILD_PROBE_TIMEOUT = int(os.environ.get("XSPAWNER_CHILD_PROBE_TIMEOUT", "5"))
PORT_CACHE_SIZE = 128


def _service_pid(status: dict):
    """从 ``systemctl show`` 结果中取 MainPID。

    统一用 ``.get`` 读取：systemctl 失败时 ``get_service_status`` 只返回
    ``{'name', 'error'}``，直接下标会 KeyError。未运行或取值异常时返回 None。
    """
    if status.get("ActiveState") != "active":
        return None
    try:
        return int(status.get("MainPID") or 0)
    except (TypeError, ValueError):
        return None


def _ast_name(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _find_package_manager_classes(pkg_root):
    """扫描包内子模块，找出直接继承 Manager 的类：(模块, 类名)。"""
    found = []
    for dirpath, dirnames, filenames in os.walk(pkg_root):
        dirnames[:] = [d for d in dirnames if d != "__pycache__"]
        for filename in filenames:
            if not filename.endswith(".py"):
                continue
            path = os.path.join(dirpath, filename)
            if path == os.path.join(pkg_root, "__init__.py"):
                continue
            try:
                with open(path, encoding="utf-8",
                          errors="surrogateescape") as f:
                    tree = ast.parse(f.read(), filename=path)
            except Exception:
                continue
            rel = os.path.relpath(path, pkg_root)[:-3].replace(os.sep, ".")
            for node in tree.body:
                if not isinstance(node, ast.ClassDef):
                    continue
                for base in node.bases:
                    name = _ast_name(base)
                    if name in {"Manager", "Spawner"}:
                        found.append((".{}".format(rel), node.name))
                        break
    return found


_MODULE_PACKAGE_INIT = """\
from importlib import import_module as _import_module

_source = _import_module("." + __package__.rsplit(".", 1)[-1], __package__)
globals().update({name: value for name, value in vars(_source).items()
                  if not name.startswith("__") or name not in globals()})
"""


def _package_exports_manager(pkg_root, candidates):
    """检查 __init__.py 是否已经导出候选 Manager 类。"""
    init = os.path.join(pkg_root, "__init__.py")
    try:
        with open(init, encoding="utf-8", errors="surrogateescape") as f:
            source = f.read()
        # 单文件应用下载成 ZIP 后重新上传时，保留其生成的包入口。
        if source == _MODULE_PACKAGE_INIT:
            return True
        tree = ast.parse(source, filename=init)
    except Exception:
        return False

    candidate_set = set(candidates)
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            for base in node.bases:
                name = _ast_name(base)
                if name in {"Manager", "Spawner"}:
                    return True
        if isinstance(node, ast.ImportFrom) and node.level == 1 and node.module:
            target = os.path.join(
                pkg_root, *node.module.split(".")) + ".py"
            if not os.path.isfile(target):
                continue
            for alias in node.names:
                if (".{}".format(node.module), alias.name) in candidate_set:
                    return True
    return False


def _normalize_package_exports(pkg_root, stem):
    """包内类只在子模块、__init__.py 未导出时，生成最小导出语句。

    某些历史应用包的 __init__.py 只有版本号甚至引用了不存在的模块，
    Worker 在包顶层找不到 Manager 类；这里根据子模块中的类补一条
    ``from .module import Class``，使包可以直接被加载。
    """
    candidates = _find_package_manager_classes(pkg_root)
    if not candidates:
        return
    if _package_exports_manager(pkg_root, candidates):
        return

    chosen = candidates[0]
    for candidate in candidates:
        if candidate[1].lower() == stem.lower():
            chosen = candidate
            break
    init = os.path.join(pkg_root, "__init__.py")
    with open(init, "w", encoding="utf-8") as f:
        f.write("# generated by xspawner: export package Manager class\n")
        f.write("from {} import {}\n".format(chosen[0], chosen[1]))


def _stage_app_package(stem, ext, fdata):
    """把上传内容暂存为 <stem>/ 包目录，返回 staging 根目录。

    .py 保留为 <stem>/<stem>.py，由生成的 __init__.py 导出其成员。
    .zip 必须包含 <stem>/__init__.py。
    调用方负责把 staging/<stem> 移动到应用目录并覆盖旧版本。
    """
    root = os.path.realpath(APP_DIR)
    staging = tempfile.mkdtemp(
        prefix=".xspawner-{}-".format(stem), dir=root)
    try:
        pkg_stage = os.path.join(staging, stem)
        if ext == ".py":
            if stem.lower() == "__init__":
                raise ValueError("__init__.py is reserved for the package entry point")
            os.makedirs(pkg_stage)
            with open(os.path.join(pkg_stage, stem + ".py"), "wb") as f:
                f.write(fdata)
            with open(os.path.join(pkg_stage, "__init__.py"), "w", encoding="utf-8") as f:
                # 保留原模块的可见成员，供应用入口类和模型发现使用。
                f.write(_MODULE_PACKAGE_INIT)
        elif ext == ".zip":
            with zipfile.ZipFile(io.BytesIO(fdata), "r") as zipf:
                names = zipf.namelist()
                if (stem + "/__init__.py") not in names:
                    raise ValueError(
                        "zip must contain {}/__init__.py".format(stem))
                for entry in names:
                    if not entry:
                        continue
                    try:
                        app_realpath(entry)
                    except ValueError:
                        raise ValueError(
                            "zip entry escapes: {}".format(entry))
                    normalized = os.path.normpath(entry)
                    if normalized != stem and not normalized.startswith(
                            stem + os.sep):
                        raise ValueError(
                            "zip entry not under {}/: {}".format(stem, entry))
                zipf.extractall(staging)
                if not os.path.isdir(pkg_stage):
                    raise ValueError(
                        "zip has no {} directory".format(stem))
        else:
            raise ValueError(
                "unsupported app file type: {}".format(ext))
        return staging
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise


class AppDependencyError(RuntimeError):
    """无法解析或安装 PEP 723 依赖。"""


def _get_script_requirements(code, filename):
    # pipx 1.7.1 的 PEP 723 解析器支持本项目的 Python 3.8 运行环境。
    try:
        from pipx.commands.run import _get_requirements_from_script
        return _get_requirements_from_script(code) or []
    except Exception as e:
        raise AppDependencyError(f"Invalid PEP 723 metadata in {filename}: {e}") from e


def _install_requirements(requirements):
    if not requirements:
        return
    try:
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "--no-input", "--", *requirements],
            capture_output=True, text=True, errors="replace", check=True,
            timeout=300)
    except subprocess.CalledProcessError as e:
        detail = (e.stderr or e.stdout or "").strip()
        raise AppDependencyError(
            f"pip failed with exit code {e.returncode}: {detail[-2000:]}") from e
    except subprocess.TimeoutExpired as e:
        raise AppDependencyError("pip installation timed out after 300 seconds") from e
    except OSError as e:
        raise AppDependencyError(f"Could not run pip: {e}") from e
    importlib.invalidate_caches()


def _install_app_dependencies(pkg_stage):
    requirements = {}
    for directory, dirs, files in os.walk(pkg_stage):
        dirs.sort()
        for name in sorted(files):
            if not name.endswith(".py"):
                continue
            path = os.path.join(directory, name)
            module = os.path.relpath(path, pkg_stage)
            try:
                with tokenize.open(path) as source:
                    code = source.read()
            except Exception as e:
                raise AppDependencyError(f"Could not read {module}: {e}") from e
            for requirement in _get_script_requirements(code, module):
                requirements[requirement] = None
    _install_requirements(requirements)


def _app_class_available(stem):
    """重新导入 <stem>/ 包，检查其中是否存在 Manager 子类。"""
    importlib.invalidate_caches()
    mod_name = service_module_name(stem)
    for name in list(sys.modules):
        if name == mod_name or name.startswith(mod_name + "."):
            sys.modules.pop(name, None)
    try:
        return get_similar_cls(mod_name, "Manager", 1)
    except Exception:
        return None


def _take_activated_sockets():
    """取出 systemd socket activation 传进来的监听 socket。

    systemd 通过 LISTEN_PID/LISTEN_FDS 约定：socket 从 fd 3 开始连续排列。
    返回 socket 列表并清理环境变量，避免被子进程误继承。
    """
    listen_pid = os.environ.get("LISTEN_PID")
    listen_fds = os.environ.get("LISTEN_FDS")
    if not listen_pid or not listen_fds:
        return []
    try:
        if int(listen_pid) != os.getpid():
            return []
        count = int(listen_fds)
    except ValueError:
        return []

    socks = []
    for i in range(count):
        try:
            sock = socket.socket(fileno=3 + i)
        except OSError:
            continue
        sock.setblocking(False)
        socks.append(sock)

    for key in ("LISTEN_PID", "LISTEN_FDS", "LISTEN_FDNAMES"):
        os.environ.pop(key, None)
    return socks


##############################################################################
# Classes
##############################################################################

# PingPongHandler 判断服务事件循环能否调度，但不保证“事件循环正常、业务队列未卡住”。
class PingPongHandler(tornado.web.RequestHandler):
    SUPPORTED_METHODS = ("GET",)
    # ping/pong test
    def get(self):
        self.write('pong')
        self.finish()

class HomePageHandler(tornado.web.RequestHandler):
    SUPPORTED_METHODS = ("GET",)
    def get(self):
        self.set_header("Content-Type", "text/html")
        self.render("static/index.html")


class ResourceHandler(tornado.web.StaticFileHandler):
    """应用静态文件处理器，挂载在 ``/static/(.*)``。

    映射关系::

        /static/<path>  ->  APP_DIR/<app>/static/<path>

    根目录在 ``Worker.__init__`` 中解析为绝对路径（``os.path.abspath``），
    因此不受服务工作目录变化影响；路径穿越、目录访问由
    ``StaticFileHandler`` 自身拦截（越界 403，目录 403，缺失 404）。

    注意：``/static/*`` 是公开可读的，和 administrator 的 UI 口令无关，
    不要在该目录放密钥等敏感文件。
    """

    def set_default_headers(self):
        self.set_header('Cache-Control', 'max-age=0, no-cache, no-store, must-revalidate')
        self.set_header('Pragma', 'no-cache')
        self.set_header('Expires', '0')


class ApiHandler(tornado.web.RequestHandler):
    SUPPORTED_METHODS = ("POST", "GET", "OPTIONS")
    # path_map is path to handlers like dict {<post path> : <handle function>}
    #   url path begins with '/'
    path_map = {}

    def options(self):
        self.set_status(204)
        self.finish()

    def set_default_headers(self):
        self.set_header("Access-Control-Allow-Origin", "*")
        self.set_header("Access-Control-Allow-Headers", "X-Requested-With, Content-Type")
        self.set_header("Access-Control-Allow-Methods", "POST,GET,OPTIONS")

    async def _handle(self, path, headers, body, content_type):
        """POST/GET 共用的转发+等待+回写逻辑。"""
        gInstance = Worker.getInstance()
        assert gInstance
        q = gInstance._req_queue

        if path not in self.path_map:
            self.write('false')
            self.finish()
            return

        future = tornado.concurrent.Future()
        condition = tornado.locks.Condition()
        await q.put((future, condition, path, headers, body))

        cond_res = await condition.wait(
            timeout=datetime.timedelta(seconds=API_WAIT_TIMEOUT))
        if cond_res and future.done():
            result = future.result()
            if isinstance(result, tuple):
                # download file
                fdata, fname = result
                assert isinstance(fname, str) and isinstance(fdata, bytes)
                self.set_header('Content-Type', 'application/octet-stream')
                self.set_header('Content-Disposition',
                                'attachment; filename=%s' % fname)
                self.write(fdata)
            else:
                self.set_header('Content-Type', content_type)
                self.write(result if isinstance(result, str)
                           else json.dumps(result))
        else:
            self.write('false')
        self.finish()

    async def post(self):
        """ handle http/post request with data in body"""
        await self._handle(
            path=self.request.path,
            headers=self.request.headers,
            body=self.request.body,
            content_type='application/json',
        )

    async def get(self):
        """ handle http/get request with arguments in url"""
        reqargs = self.request.arguments
        args = {arg: reqargs[arg][0].decode() for arg in reqargs}
        await self._handle(
            path=self.request.path,
            headers=dict(self.request.headers.get_all()),
            body=json.dumps(args).encode(),
            content_type='text/html; charset=utf-8',
        )

    @classmethod
    def route(cls, path):
        def decorator(f):
            cls.path_map[path] = f
            return f
        return decorator


class UiHandler:
    path_map = {}

    def __new__(cls, path, srv):
        f = cls.path_map[path]
        if inspect.iscoroutinefunction(inspect.unwrap(f)):
            # PyWebIO 的 config 装饰器可能把协程包装成同步函数。
            @functools.wraps(f)
            async def application():
                return await f(srv)
        else:
            application = functools.partial(f, srv)
        WIOHandler = pywebio.platform.tornado.webio_handler(
            application,
            reconnect_timeout=3,
            allowed_origins=['*']
        )
        return WIOHandler

    @classmethod
    def route(cls, path):
        def decorator(f):
            cls.path_map[path] = f
            return f
        return decorator


def _proxy_headers(headers, *excluded):
    blocked = {
        "connection", "keep-alive", "proxy-connection", "proxy-authenticate",
        "proxy-authorization", "te", "trailer", "transfer-encoding", "upgrade",
        *excluded,
    }
    blocked.update(token.strip().lower() for token in headers.get("Connection", "").split(","))
    forwarded = tornado.httputil.HTTPHeaders()
    for name, value in headers.get_all():
        if name.lower() not in blocked:
            forwarded.add(name, value)
    return forwarded


class _ProxyResponse(tornado.httputil.HTTPMessageDelegate):
    def __init__(self, handler, connection):
        self.handler = handler
        self.connection = connection
        self.started = False
        self.committed = False
        self.complete = False
        self.interrupted = False

    async def headers_received(self, start_line, headers):
        code = start_line.code
        if code < 200:
            if code == 101:
                raise tornado.httputil.HTTPInputError("Unexpected protocol upgrade")
            return

        self.started = True
        self.handler.set_status(code, reason=start_line.reason)
        forwarded = _proxy_headers(headers, "content-length")
        for name in forwarded:
            self.handler.clear_header(name)
        for name, value in forwarded.get_all():
            self.handler.add_header(name, value)
        length = headers.get("Content-Length", "")
        if "Transfer-Encoding" not in headers and length.isascii() and length.isdecimal():
            self.handler.set_header("Content-Length", length)

        if headers.get("Content-Type", "").partition(";")[0].strip().lower() == "text/event-stream":
            self.committed = True
            await self.handler.flush()

        if (self.handler.request.method != "HEAD" and code not in (204, 304)
                and "Content-Length" not in headers and "Transfer-Encoding" not in headers):
            # HTTP1Connection 会缓冲以 EOF 结束的响应。直接从其流读取以保持逐块转发。
            stream = self.connection.detach()
            while True:
                try:
                    chunk = await stream.read_bytes(65536, partial=True)
                except tornado.iostream.StreamClosedError as exc:
                    if exc.real_error is not None:
                        raise
                    self.finish()
                    break
                await self.data_received(chunk)

    async def data_received(self, chunk):
        if chunk:
            self.committed = True
            self.handler.write(chunk)
            await self.handler.flush()

    def finish(self):
        self.complete = self.started and not self.interrupted

    def on_connection_close(self):
        self.interrupted = True


class ProxyHandler(tornado.websocket.WebSocketHandler):
    SUPPORTED_METHODS = ("GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS")
    PREFIX = "/proxy"

    @classmethod
    def child_addr(cls, parent_addr, child_id):
        return f"{parent_addr}{cls.PREFIX}/{child_id}"

    def initialize(self):
        self._http_stream = None
        self._upstream_ws = None
        self._ws_reader = None
        self._downstream_closed = False

    def _upstream_target(self, rest):
        # Tornado 已解码路由参数。取原始路径的对应后缀，保留 %2F 等转义。
        path = quote(self.request.path, safe="/%:@!$&'()*+,;=-._~")
        if rest:
            positions = list(re.finditer(r"%[0-9a-fA-F]{2}|.", path))
            path = path[positions[-len(rest.encode("utf-8"))].start():]
        else:
            path = ""
        return "/" + path + (("?" + self.request.query) if self.request.query else "")

    def _forward_headers(self, *excluded):
        headers = _proxy_headers(self.request.headers, "content-length", "expect", *excluded)
        headers["X-Forwarded-For"] = self.request.remote_ip
        headers["X-Forwarded-Proto"] = self.request.protocol
        headers["X-Forwarded-Host"] = self.request.host
        return headers

    async def _proxy(self, srv_id, rest):
        manager = self.settings.get("proxy_manager")
        if not isinstance(manager, Manager):
            raise tornado.web.HTTPError(404)

        headers = self.request.headers
        websocket = self.request.method == "GET" and headers.get("Upgrade", "").lower() == "websocket"
        if websocket:
            connection_tokens = {token.strip().lower() for token in headers.get("Connection", "").split(",")}
            if ("upgrade" not in connection_tokens
                    or headers.get("Sec-WebSocket-Version") not in ("7", "8", "13")
                    or not headers.get("Sec-WebSocket-Key")):
                await super().get(srv_id, rest)
                return

        srv_port = await manager.getPort(srv_id)
        if self._downstream_closed:
            self._auto_finish = False
            return
        if srv_port is None:
            raise tornado.web.HTTPError(404)
        target = self._upstream_target(rest)
        if not websocket and self.request.method in ("GET", "HEAD") \
                and not rest and not self.request.path.endswith("/"):
            # 相对重定向保留子服务首页的请求路径。
            self.redirect(self.request.path.rsplit("/", 1)[-1] + target)
            return
        if websocket:
            await self._proxy_websocket(srv_port, target)
        else:
            await self._proxy_http(manager, srv_id, srv_port, target)

    async def _proxy_http(self, manager, srv_id, port, target):
        client = tornado.tcpclient.TCPClient()
        response = None
        try:
            self._http_stream = await client.connect("127.0.0.1", port, timeout=60)
            if self._downstream_closed:
                return
            params = tornado.http1connection.HTTP1ConnectionParameters(
                header_timeout=60, max_body_size=sys.maxsize,
            )
            connection = tornado.http1connection.HTTP1Connection(
                self._http_stream, is_client=True, params=params,
            )
            headers = self._forward_headers("host")
            headers["Host"] = f"127.0.0.1:{port}"
            headers["Connection"] = "close"
            body = self.request.body
            method = self.request.method
            if body or method in ("POST", "PUT", "PATCH"):
                headers["Content-Length"] = str(len(body))
            await connection.write_headers(
                tornado.httputil.RequestStartLine(method, target, "HTTP/1.1"), headers, body,
            )
            connection.finish()
            response = _ProxyResponse(self, connection)
            await connection.read_response(response)
            if self._downstream_closed:
                return
            if not response.complete:
                raise tornado.httputil.HTTPInputError("Incomplete upstream response")
            await self.finish()
        except Exception as exc:
            if self._downstream_closed:
                return
            manager.eLog(f"proxy {self.request.method} {srv_id} failed: {exc}")
            if response and response.committed:
                self._auto_finish = False
                self.request.connection.close()
            else:
                raise tornado.web.HTTPError(502) from exc
        finally:
            if self._http_stream:
                self._http_stream.close()
            client.close()

    async def _proxy_websocket(self, port, target):
        headers = self._forward_headers(
            "sec-websocket-key", "sec-websocket-version",
            "sec-websocket-extensions", "sec-websocket-protocol",
        )
        # 保留外部 Host 和 Origin，由上游应用执行其原有的来源校验。
        headers["Host"] = self.request.host
        protocols = [item.strip() for item in
                     self.request.headers.get("Sec-WebSocket-Protocol", "").split(",") if item.strip()]
        url = f"ws://127.0.0.1:{port}{target}"
        request = tornado.httpclient.HTTPRequest(
            url, headers=headers, connect_timeout=10, request_timeout=10,
        )
        try:
            self._upstream_ws = await tornado.websocket.websocket_connect(
                request, subprotocols=protocols, max_message_size=self.max_message_size,
            )
        except Exception as exc:
            if self._downstream_closed:
                return
            if isinstance(exc, tornado.httpclient.HTTPClientError) and 400 <= exc.code < 500:
                raise tornado.web.HTTPError(exc.code) from exc
            raise tornado.web.HTTPError(502) from exc
        try:
            if not self._downstream_closed:
                if self._upstream_ws.selected_subprotocol not in [None, *protocols]:
                    raise tornado.web.HTTPError(502)
                for cookie in self._upstream_ws.headers.get_list("Set-Cookie"):
                    self.add_header("Set-Cookie", cookie)
                await super().get(*self.path_args)
        finally:
            self._upstream_ws.close()
            if self._ws_reader:
                self._ws_reader.cancel()
                await _wait_for_task_exit(self._ws_reader)

    def check_origin(self, origin):
        return True  # 原始 Origin 和 Host 已交由上游应用校验。

    def select_subprotocol(self, subprotocols):
        return self._upstream_ws.selected_subprotocol

    def open(self, srv_id, rest):
        self._ws_reader = create_task(self._relay_websocket())

    async def _relay_websocket(self):
        try:
            while True:
                message = await self._upstream_ws.read_message()
                if message is None:
                    self.close(self._upstream_ws.close_code, self._upstream_ws.close_reason)
                    return
                await self.write_message(message, binary=isinstance(message, bytes))
        except (tornado.iostream.StreamClosedError, tornado.websocket.WebSocketClosedError):
            self.close()

    async def on_message(self, message):
        try:
            await self._upstream_ws.write_message(message, binary=isinstance(message, bytes))
        except (tornado.iostream.StreamClosedError, tornado.websocket.WebSocketClosedError):
            self.close()

    def on_close(self):
        if self._upstream_ws:
            self._upstream_ws.close(self.close_code, self.close_reason)

    def on_connection_close(self):
        self._downstream_closed = True
        self._auto_finish = False
        if self._http_stream:
            self._http_stream.close()
        super().on_connection_close()

    get = post = put = delete = patch = head = options = _proxy


async def _wait_for_task_exit(task):
    """等待已取消任务完成清理。"""
    try:
        await task
    except (CancelledError, Exception):
        pass


class DrvHandler:
    """调度服务实例上的延时或周期协程方法，时间单位为秒。"""

    def __init__(self, service):
        self._service = service
        self._tasks = []
        self._stopped = False

    @staticmethod
    def call(offset, period=None, *, finished=False):
        """offset 秒后首次执行，period 为 None 或 0 时仅执行一次。"""
        condition = finished if callable(finished) else None
        scheduled = condition is not None or not finished
        if scheduled and period is not None and (not math.isfinite(period) or period < 0):
            raise ValueError("period must be finite and non-negative, or None")
        if scheduled and (not math.isfinite(offset) or offset < 0):
            raise ValueError("offset must be finite and non-negative")

        def decorate(method):
            if not inspect.iscoroutinefunction(method):
                raise TypeError("DrvHandler.call requires an async instance method")
            inspect.signature(method).bind(object())
            if scheduled:
                method._controller_schedule = offset, period, condition
            return method

        return decorate

    def start(self, started_at):
        """以服务的单调时钟启动时间为基准，启动已标记的任务。"""
        if self._stopped or self._tasks:
            return

        # 派生类覆盖的方法以派生类声明为准，扫描时不访问实例属性。
        methods = {}
        for cls in reversed(type(self._service).__mro__):
            methods.update(vars(cls))
        for name, method in methods.items():
            if not inspect.iscoroutinefunction(method):
                continue
            schedule = getattr(method, "_controller_schedule", None)
            if schedule is None:
                continue
            offset, period, condition = schedule
            bound_method = method.__get__(self._service)
            self._tasks.append(tornado.gen.convert_yielded(
                self._run(bound_method, period, started_at + offset, condition)
            ))

    async def _run(self, method, period, deadline, condition):
        while not self._stopped:
            await tornado.gen.sleep(max(0, deadline - time.monotonic()))
            try:
                if condition is not None:
                    finished = condition(self._service)
                    if inspect.isawaitable(finished):
                        finished = await finished
                    if finished:
                        return
                await method()
            except Exception:
                self._service.eLog(f"DrvHandler {method.__name__} failed", traceback.format_exc())

            if not period:
                return

            # 沿用启动时的时间表，跳过执行期间错过的周期。
            elapsed_periods = math.floor((time.monotonic() - deadline) / period)
            deadline += max(1, elapsed_periods + 1) * period

    async def stop(self):
        """取消任务并等待协程完成清理。"""
        if not self._stopped:
            self._stopped = True
            for task in self._tasks:
                task.cancel()
        if self._tasks:
            await tornado.gen.multi([_wait_for_task_exit(task) for task in self._tasks])
            self._tasks.clear()


class Workerable(object):

    def __init__(self, config: Config, **others):
        raise NotImplementedError

    # config

    def getConfig(self):
        raise NotImplementedError

    # store

    async def getAggs(self):
        raise NotImplementedError

    async def getValues(self, agg=None):
        raise NotImplementedError

    async def getValue(self, id):
        raise NotImplementedError

    async def checkId(self, id: str) -> bool:
        raise NotImplementedError

    async def addValue(self, id, value, agg=None):
        raise NotImplementedError

    async def updateValue(self, id, value):
        raise NotImplementedError

    async def delValue(self, id):
        raise NotImplementedError

    # Communication

    def getAddr(self):
        raise NotImplementedError

    def getLocalAddr(self, port):
        raise NotImplementedError

    async def postJson(self, url, jdata, timeout):
        raise NotImplementedError

    async def postForm(self, url, fdata, fname, fargs, timeout):
        raise NotImplementedError


class Worker(Workerable):
    _instance = None
    _logger = None
    _loop = None
    _config: Config = None
    _store: Type[Store] = Store
    _scheme = "http"

    # host is external access address
    # port is internal listening port
    # _config is immutable boot parameters for _instance
    # _ioloop is the only main event loop
    # _server is http server instance
    # _logger is a Log instance
    # _instance is xspawner singleton service

    def __new__(cls, *args, **kwargs):
        if cls in (Worker, Manager):
            raise TypeError(f"{cls.__name__} is a base class. Instantiate a subclass.")
        return super().__new__(cls)

    def __init__(self, config, **kwargs):
        config = local_service_config(config)
        print("__init__ BEG {} {}".format(config, kwargs))
        self._config = config
        ssl_context = None
        if config.ssl and config.certfile and config.keyfile:
            ssl_context = getSSLContext(config.certfile, config.keyfile)
            if ssl_context is None:
                raise ValueError("TLS certificate and private key files must exist")
        self._scheme = "https" if ssl_context is not None else "http"
        self._controller = DrvHandler(self)

        self._fatal = False
        self._stopping = False
        self._graceful_stopping = False

        # core queue
        self._ioloop = tornado.ioloop.IOLoop.current()

        # create request queue
        self._req_queue = tornado.queues.Queue(256)


        # start logger
        self._logger = Log(
            config.id,
            "file",
            self.getLogFile(),
            config.severity
        )
        set_store_logger(self._logger)

        handlers = []
        # user handlers are prior
        for path in ApiHandler.path_map:
            handlers.append((path, ApiHandler))
        for path in UiHandler.path_map:
            handlers.append((path, UiHandler(path, self)))
        # fixed handlers are at the bottom
        handlers.extend([
            (r"/", HomePageHandler),
            (r"/ping", PingPongHandler)
        ])
        if config.app != ADMINISTRATOR:
            static_dir = os.path.abspath(RES_DIR_TEMP.format(config.app))
            handlers.append((r"/static/(.*)", ResourceHandler, {"path": static_dir}))
        proxy_manager = self if isinstance(self, Manager) else None
        if proxy_manager is not None:
            handlers.append((ProxyHandler.PREFIX + r"/([^/]+)/?(.*)", ProxyHandler))
        # start http server
        app = tornado.web.Application(
            handlers=handlers,
            default_host="127.0.0.1",
            proxy_manager=proxy_manager,
        )
        if ssl_context is not None:
            self._server = tornado.httpserver.HTTPServer(
                app,
                ssl_options=ssl_context
            )
            self.iLog("httpserver is with specific ssl certification")
        else:
            self._server = tornado.httpserver.HTTPServer(
                app,
                xheaders=(config.access == LOOPBACK_HOST)     # 信任来自反向代理的头信息
            )
            self.iLog("httpserver is without specific ssl certification")
        print("__init__ END")


    def dLog(self, *content):
        self._logger.debug("; ".join(str(x) for x in content))

    def iLog(self, *content):
        self._logger.info("; ".join(str(x) for x in content))

    def wLog(self, *content):
        self._logger.warning("; ".join(str(x) for x in content))

    def eLog(self, *content):
        self._logger.error("; ".join(str(x) for x in content))

    def cLog(self, *content):
        self._logger.critical("; ".join(str(x) for x in content))


    # consumer for queue
    async def loop(self):
        self.iLog("loop BEG")
        def parse_multipart_boundary(ct):
            assert isinstance(ct, str)
            [ct1, ct2] = ct.split("; ")
            [ct2a, ct2b] = ct2.split("=")
            return ct2b

        async def call_cbf(fun, *args, **kwargs):
            if inspect.iscoroutinefunction(fun):
                res = await fun(*args, **kwargs)
            else:
                res = fun(*args, **kwargs)
            return res

        def make_cbf_params(fun, ct, body):
            # fun.__code__.co_argcount = 1(self) + N({}|args|fdata, fname, farg)
            if fun.__code__.co_argcount == 1: # for UiHandler
                self.iLog("{} without params".format(fun.__code__.co_name))
                return ()
            elif fun.__code__.co_argcount == 3: # for ApiHandler I (normal)
                # transport JSON
                jdata = body.decode()
                self.iLog("{} with params {}".format(fun.__code__.co_name, jdata))
                return (json.loads(jdata),)
            elif fun.__code__.co_argcount == 5: # for ApiHandler II (upload)
                # transport File
                boundary = parse_multipart_boundary(ct)
                args, docs = dict(), dict()
                tornado.httputil.parse_multipart_form_data(boundary.encode(), body, args, docs)
                # if filename is not empty string
                #   args is dict like {"v1": [b"xyz"]}
                #   docs is dict like {"file": [{"filename": "xFEs3r8w.html", "body": b"....", "content_type": "text/html"}]
                # else
                #   args is dict like {"file": [b"...."], "v1": [b"xyz"]}
                #   docs is empty dict {}
                if docs:
                    lv = list(docs.values())
                    fdata = lv[0][0]["body"]
                    fname = lv[0][0]["filename"]
                else:
                    fdata = args.pop("file")[0]
                    fname = ""
                fargs = {k: args[k][0].decode() for k in args}
                self.iLog("{} with params [{}] {} {}".format(fun.__code__.co_name, len(fdata), fname, fargs))
                return (fdata, fname, fargs)
            else:
                self.eLog('{}: invalid argument count {}'.format(fun.__code__.co_name, fun.__code__.co_argcount))


        async for (future, condition, path, headers, body) in self._req_queue:
            try:
                fun = ApiHandler.path_map[path]
                ct = headers["Content-Type"] if "Content-Type" in headers else None
                self.dLog("make_cbf_params {} {} {}".format(fun, ct, body))
                params = make_cbf_params(fun, ct, body)
                if isinstance(params, tuple):
                    args = (self, headers, *params) if params else (self,)
                    # 应用任务取消作为本次请求的结果；消费者自身取消仍向外传播。
                    handler = tornado.gen.convert_yielded(call_cbf(fun, *args))
                    completed = tornado.concurrent.Future()
                    tornado.concurrent.future_add_done_callback(
                        handler, lambda _: tornado.concurrent.future_set_result_unless_cancelled(completed, None)
                    )
                    try:
                        await completed
                    except CancelledError:
                        handler.cancel()
                        await _wait_for_task_exit(handler)
                        raise
                    if handler.cancelled():
                        self.wLog(f"request handler cancelled: {path}")
                        res = False
                    else:
                        res = handler.result()
                    if any([isinstance(res, t) for t in (str, bool, dict , int, float, list, tuple)]):
                        if not future.done():
                            future.set_result(res)
                            condition.notify()
                    else:
                        # invalid res type
                        raise Exception("invalid response type {} {}".format(fun.__code__.co_name, res))
                else:
                    # invalid args
                    raise Exception("invalid arguments type {} {}".format(fun.__code__.co_name, params))
            except Exception as e:
                self.eLog(traceback.format_exc())
                if not future.done():
                    self.eLog(repr(e))
                    future.set_result(False)
                    condition.notify()
            finally:
                self._req_queue.task_done()
        self.cLog("loop is going to stop...")
        self.stop()
        self.iLog("loop END")


    def start(self):
        self._started_at = time.monotonic()
        self.iLog("start BEG")
        self._fatal = False
        self._stopping = False
        self._graceful_stopping = False
        try:
            with ExitStack() as cleanup:
                self._install_signal_handlers(cleanup)
                self._run_server()
        finally:
            try:
                self._ioloop.run_sync(self._controller.stop)
            except Exception:
                self.eLog(traceback.format_exc())
            try:
                self._ioloop.close()
            except Exception:
                self.eLog(traceback.format_exc())
        if self._fatal:
            self.cLog("start END fatal, sys.exit(1)")
            sys.exit(1)
        self.iLog("start END")

    def _run_server(self):
        self._ioloop.add_callback(self.loop)
        self._ioloop.add_callback(self._start_store)

        activated = _take_activated_sockets()
        try:
            if activated:
                # systemd socket activation：监听 socket 由 systemd 持有，
                # 服务重启/升级期间端口不会关闭。
                self._server.add_sockets(activated)
                self.iLog(
                    "listening on systemd-activated socket(s) {}".format(
                        len(activated)))
            else:
                self._server.listen(
                    self._config.port, address=self._config.access)
                self.iLog(
                    "listening to port {}...".format(self._config.port))
        except Exception:
            self.eLog(traceback.format_exc())
            sys.exit(1)
        try:
            self._ioloop.start()
            self.iLog("ioloop stopped")
        except Exception:
            self.eLog(traceback.format_exc())
            self._fatal = True

    def _install_signal_handlers(self, cleanup):
        # 信号处理函数只写通知；停机逻辑在 IOLoop 的可读事件中执行。
        with ExitStack() as handlers:
            try:
                reader, writer = socket.socketpair()
                handlers.callback(reader.close)
                handlers.callback(writer.close)
                reader.setblocking(False)
                writer.setblocking(False)

                def notify(signum, frame):
                    try:
                        writer.send(b"x")
                    except BlockingIOError:
                        pass  # 已有通知等待读取

                def on_signal(fd, events):
                    reader.recv(4096)
                    self._graceful_stop()

                self._ioloop.add_handler(reader, on_signal, self._ioloop.READ)
                handlers.callback(self._ioloop.remove_handler, reader)
                previous = signal.signal(signal.SIGTERM, notify)
                handlers.callback(signal.signal, signal.SIGTERM, previous)
            except (OSError, ValueError, RuntimeError) as e:
                self.wLog(f"cannot install SIGTERM handler: {e}")
                return
            cleanup.callback(handlers.pop_all().close)
            self.iLog("SIGTERM handler installed")

    def _graceful_stop(self):
        """systemd stop/restart 时先停止 accept，再给在途请求留出排空时间。"""
        if getattr(self, "_graceful_stopping", False):
            return
        self._graceful_stopping = True
        self._ioloop.add_callback(self._controller.stop)
        self.wLog("SIGTERM received: stop accepting, drain in-flight requests")
        try:
            self._server.stop()
        except Exception:
            self.eLog(traceback.format_exc())
        try:
            grace = float(os.environ.get("XSPAWNER_SHUTDOWN_GRACE", "2"))
        except ValueError:
            grace = 2.0
        if grace < 0:
            grace = 0.0
        self.iLog(f"shutdown grace {grace}s")
        self._ioloop.call_later(grace, self._force_exit)

    def _force_exit(self):
        """排空后强制退出，避免非 daemon 线程拖住 systemd 的 stop 流程。"""

        async def _finish():
            try:
                await self._controller.stop()
            except Exception:
                self.eLog(traceback.format_exc())
            finally:
                os._exit(0)

        self._ioloop.add_callback(_finish)

    def stop(self):
        if getattr(self, "_stopping", False):
            return
        self._stopping = True
        self.iLog("stop BEG")
        self.cLog("This instance {}:{} is stopping ...".format(self.__class__, self._config.port))

        async def _shutdown():
            try:
                await self._controller.stop()
            except Exception:
                self.eLog(traceback.format_exc())
            finally:
                self._server.stop()
                self._ioloop.stop()

        self._ioloop.add_callback(_shutdown)
        self.iLog("stop END")

    def getAddr(self):
        self.dLog("getAddr BEG")
        config = self._config
        parent_addr = os.environ.get("XSPAWNER_PARENT_ADDR") if config.parent else ""
        if parent_addr:
            addr = ProxyHandler.child_addr(parent_addr, config.id)
        else:
            addr = f"{self._scheme}://{config.host}:{config.port}"
        self.dLog(f"getAddr END {addr}")
        return addr

    def getLocalAddr(self, port=None):
        self.dLog(f"getLocalAddr BEG {port}")
        config = self._config
        port = config.port if port is None else port
        scheme = self._scheme if port == config.port else "http"
        addr = f"{scheme}://{LOOPBACK_HOST}:{port}"
        self.dLog("getLocalAddr END")
        return addr

    def getPid(self):
        return os.getpid()

    async def _start_store(self):
        await self.add_store()
        if not (self._fatal or self._stopping or self._graceful_stopping):
            self._controller.start(self._started_at)

    async def add_store(self):
        self.iLog("add_store BEG")
        try:
            connection_str = LOCAL_DB_URL
            app = self._config.app
            app_module = None if app == ADMINISTRATOR else service_module_name(app)
            # 每个服务实例用自己的状态表 t_<服务标识>，必须在建表前设定
            set_store_table(self._config.id)
            await open_database(connection_str, app_module=app_module)
            # 服务自身的配置在 self._config 中；
            # 子服务的配置由父服务（一般是 administrator）创建时写入状态表。
            self.iLog("add_store END")
        except Exception as e:
            self.eLog(f"add_store raise {e}")
            self.cLog("add_store failed, no db => fatal")
            self._fatal = True
            self._server.stop()
            self._ioloop.stop()

    def getConfig(self) -> Config:
        """返回实例内部的配置元组 self._config。"""
        return self._config

    async def getAggs(self) -> list:
        return await self._store.getAggs()

    async def getValues(self, agg=None) -> dict:
        return await self._store.getValues(agg=agg)

    async def getValue(self, id: str):
        return await self._store.getValue(id)

    async def checkId(self, id: str) -> bool:
        return await self._store.checkId(id)

    async def addValue(self, id: str, value, agg=None) -> bool:
        return await self._store.addValue(id, value, agg=agg)

    async def updateValue(self, id: str, value) -> bool:
        return await self._store.updateValue(id, value)

    async def delValue(self, id: str) -> bool:
        return await self._store.delValue(id)

    # 所有子类共享单例
    @classmethod
    def getInstance(cls,**kwargs):
        if Worker._instance is None:
            Worker._instance = cls(
                **kwargs
            )
            print("{}::getInstance Worker's singleton is created".format(cls.__name__))
        return Worker._instance

    @classmethod
    def isChildClass(cls, kls):
        return issubclass(kls, cls) and kls is not cls

    async def testService(self, port):
        self.iLog("testService BEG {}".format(port))
        tcp_client = tornado.tcpclient.TCPClient()
        try:
            stream = await tcp_client.connect("127.0.0.1", port)
            stream.close()  # connect succeed and clost it
            self.iLog("testService END true")
            return True
        except Exception as e:
            self.eLog(f'WARN: 127.0.0.1:{port} is not connected: {e}')
            self.wLog("testService END false")
            return False    # failed and stop connect try

    async def waitService(self, port, timeout=30, interval=0.5):
        self.iLog(f"waitService BEG port={port} timeout={timeout}")
        deadline = time.time() + timeout
        tcp_client = tornado.tcpclient.TCPClient()
        attempt = 0
        while time.time() < deadline:
            attempt += 1
            try:
                stream = await tcp_client.connect("127.0.0.1", port)
                stream.close()
                self.iLog(f"waitService END ready 127.0.0.1:{port} (attempt {attempt})")
                return True
            except Exception as e:
                self.iLog(f"waitService attempt {attempt} failed: {type(e).__name__}: {e}")
            await tornado.gen.sleep(interval)
        self.eLog(f"waitService END timeout 127.0.0.1:{port}")
        return False

    # jdata is dict or bool/int/list or None
    async def postJson(self, url, jdata, timeout=HTTP_REQUEST_TIMEOUT):
        self.iLog("postJson BEG {} {}".format(url, jdata))
        headers = {
            "Content-Type": "application/json"
        }
        body = json.dumps(jdata) 
        rt = await postAsync(url, headers, body, timeout=timeout)
        self.iLog("postJson END {}".format(rt))
        return rt

    # fdata is bytes
    # fname is str
    # fargs is dict of {str:str}
    async def postForm(self, url, fdata, fname, fargs={}, timeout=HTTP_REQUEST_TIMEOUT):
        self.iLog("postForm BEG {} {} {} {}".format(url, fdata, fname, fargs))
        args = {k: [str(fargs[k]).encode()] for k in fargs}
        docs = {
            "file": [
                {
                    "filename": fname,
                    "body": fdata,
                    "content_type": get_file_type(fname)
                }
            ]
        } if fdata or fname else {}
        headers, body = make_multipart_request(args, docs)
        rt = await postAsync(url, headers, body, timeout=timeout)
        self.iLog(f"postForm END {rt}")
        return rt

    def getLogFile(self):
        return LOG_FILE

    def getPidTime(self, pid=None):
        if not pid:
            pid = self.getPid()
        try:
            process = psutil.Process(pid)
            start_timestamp = process.create_time()
            formatted_time = datetime.datetime.fromtimestamp(start_timestamp).strftime("%Y-%m-%d %H:%M:%S")
            return formatted_time
        except Exception as e:
            self.eLog("exception getPidTime: {}".format(str(e)))
            return "unknown"


    def getClassName(self):
        return self.__class__.__name__

    def getVersion(self):
        app = self._config.app
        if app == ADMINISTRATOR:
            return __version__
        app_vsn_path = f"{service_module_name(app)}.__version__"
        if is_module_available(app_vsn_path):
            vsn_mod = importlib.import_module(app_vsn_path)
            if hasattr(vsn_mod, "__version__"):
                return vsn_mod.__version__
        return "undefined"

    def getInfo(self):
        info = self._config._asdict()
        info["addr"] = self.getAddr()
        info["class"] = self.getClassName()
        info["vsn"] = self.getVersion()
        info["pid"] = self.getPid()
        info["start_time"] = self.getPidTime(self.getPid())
        info["work_dir"] = getWorkDir()
        info["logfile"] = self.getLogFile()
        return info

    @ApiHandler.route("/get_config")
    def _get_config(self, headers: dict, data: dict):
        return self._config._asdict()

    @ApiHandler.route("/get_info")
    async def _get_info(self, headers: dict, data: dict):
        return self.getInfo()


class Manager(Worker): # NOQA

    async def _child_records(self, parent_id=None):
        if parent_id is None or parent_id == self._config.id:
            parent_id = self._config.id
            records = await self.getValues(agg=CHILDREN_AGG)
        else:
            records = await get_service_values(parent_id, CHILDREN_AGG)
        return {
            value["id"]: (key, value) for key, value in records.items()
            if is_config_data(value) and value["parent"] == parent_id
            and is_valid_service_id(value["id"]) and value["id"] != parent_id
        }

    async def isLeaf(self) -> bool:
        """Return whether this service has no registered direct children."""
        return not await self._child_records()

    async def getChildConfigs(self) -> dict:
        """Return registered child configurations keyed by service ID."""
        return {child_id: value for child_id, (_, value) in (await self._child_records()).items()}

    async def getChildConfig(self, child_id: str) -> Optional[dict]:
        """Return the registered child configuration, or None."""
        record = (await self._child_records()).get(child_id)
        return record[1] if record else None

    async def _brother_records(self):
        parent_id = self._config.parent
        if not parent_id:
            return {}
        records = await self._child_records(parent_id)
        records.pop(self._config.id, None)
        return records

    async def getBrothers(self):
        """Return IDs of other services registered under the same parent."""
        return list(await self._brother_records())

    async def postParent(self, path, header, body):
        """POST to a route on the immediate parent and return the parsed reply."""
        parent_id = self._config.parent
        if not parent_id:
            raise RuntimeError("The root service has no parent")
        if not is_valid_service_id(parent_id):
            raise ValueError(f"Invalid parent service ID: {parent_id!r}")
        socket_path = os.path.join(SERVICE_DIR, f"{unit_name(parent_id)}.socket")
        with open(socket_path, encoding="utf-8") as socket_file:
            listen = next((line[len("ListenStream="):].strip() for line in socket_file
                           if line.startswith("ListenStream=")), "")
        port = listen.rpartition(":")[2]
        if not is_valid_port(port):
            raise ValueError(f"Invalid listening port for parent service {parent_id!r}: {listen!r}")
        port = int(port)
        # Only the root port can use TLS. The socket file identifies the immediate parent.
        root_addr = urlparse(os.environ.get("XSPAWNER_PARENT_ADDR", ""))
        addr = get_local_url(port, use_ssl=(root_addr.scheme == "https" and root_addr.port == port))
        return await postAsync(f"{addr}/{path.lstrip('/')}", header, body)

    async def postChild(self, child_id, path, header, body):
        """POST to a route on a registered direct child and return the parsed reply."""
        if not is_valid_service_id(child_id):
            raise ValueError(f"Invalid child service ID: {child_id!r}")
        config = await self.getChildConfig(child_id)
        return await self._post_related_service("child", child_id, config, path, header, body)

    async def postBrother(self, brother_id, path, header, body):
        """POST to a route on a registered sibling and return the parsed reply."""
        if not is_valid_service_id(brother_id):
            raise ValueError(f"Invalid brother service ID: {brother_id!r}")
        record = (await self._brother_records()).get(brother_id)
        config = record[1] if record else None
        return await self._post_related_service("brother", brother_id, config, path, header, body)

    async def _post_related_service(self, relation, service_id, config, path, header, body):
        if config is None:
            raise LookupError(f"{relation.capitalize()} service {service_id!r} is not registered")
        port = config["port"]
        if not is_valid_port(port) or int(port) == self._config.port:
            raise ValueError(f"Invalid port for {relation} service {service_id!r}: {port!r}")
        addr = self.getLocalAddr(int(port))
        return await postAsync(f"{addr}/{path.lstrip('/')}", header, body)

    async def getPort(self, id: str) -> Optional[int]:
        """Find a registered descendant's port, preferring the nearest level."""
        if not is_valid_service_id(id) or id == self._config.id:
            return None

        try:
            counters = await get_sqlite_change_counters()
        except Exception as exc:
            self.dLog(f"could not read port cache version: {exc}")
            counters = None
        if counters != self._port_cache_counters:
            self._port_cache = OrderedDict()
            self._port_cache_counters = counters
        cache = self._port_cache
        if id in cache:
            cache.move_to_end(id)
            return cache[id]

        port = await self._find_child_port(id)
        if port is not None and counters is not None:
            cache[id] = port
            cache.move_to_end(id)
            if len(cache) > PORT_CACHE_SIZE:
                cache.popitem(last=False)
        return port

    async def _find_child_port(self, child_id: str) -> Optional[int]:
        root_id = self._config.id
        pending = deque([root_id])
        visited = {root_id}
        tables = None
        while pending:
            parent_id = pending.popleft()
            if parent_id != root_id:
                if tables is None:
                    tables = set(await list_tables())
                if f"t_{parent_id}" not in tables:
                    continue
            records = await self._child_records(parent_id)
            record = records.get(child_id)
            if record and is_valid_port(record[1]["port"]):
                return int(record[1]["port"])
            for service_id in sorted(records.keys() - visited):
                pending.append(service_id)
                visited.add(service_id)
        return None

    def _child_proxy_base(self) -> str:
        if self._config.parent:
            return os.environ.get("XSPAWNER_PARENT_ADDR", "")
        return self.getAddr()

    def _make_child_config(self, **fields) -> Config:
        fields["parent"] = self._config.id
        return local_service_config(self._config._replace(**fields))

    async def _register_child(self, value, *, accept_existing=False):
        """登记子服务并返回 Store 主键。同一父服务的登记操作串行执行。"""
        child_id = value["id"]
        async with self._child_registration_lock:
            records = await self._child_records()
            existing = records.get(child_id)
            if existing:
                return existing[0] if accept_existing and existing[1] == value else None
            if any(config["port"] == value["port"] for _, config in records.values()):
                return None
            key = str(uuid.uuid4())
            if await self.addValue(key, value, CHILDREN_AGG):
                return key
            if accept_existing:
                existing = (await self._child_records()).get(child_id)
                if existing and existing[1] == value:
                    return existing[0]
            return None

    async def _probe_child(self, child_id, value):
        """探测子服务是否可用：/get_info 短超时成功即视为存活。"""
        port = value.get("port")
        if not port:
            return False
        child_addr = self.getLocalAddr(port)
        try:
            info = await self.postJson(
                f"{child_addr}/get_info", {}, timeout=CHILD_PROBE_TIMEOUT)
        except Exception as e:
            self.dLog("child {} probe {} failed: {}: {}".format(
                child_id, child_addr, type(e).__name__, e))
            return False
        return isinstance(info, dict)

    @DrvHandler.call(
        offset=CHILD_REAP_INTERVAL,
        period=CHILD_REAP_INTERVAL,
        finished=CHILD_REAP_INTERVAL <= 0,
    )
    async def _reap_dead_children(self):
        """一次巡检：连续 CHILD_DEAD_THRESHOLD 次不可达的子服务会被清理。"""
        if self._reaping:
            return
        self._reaping = True
        try:
            records = await self._child_records()
            seen = set()
            for child_id, (key, value) in records.items():
                seen.add(child_id)
                if child_id in self._starting_children:
                    continue

                if await self._probe_child(child_id, value):
                    self._child_failures.pop(child_id, None)
                    continue
                if child_id in self._starting_children:
                    continue

                failures = self._child_failures.get(child_id, 0) + 1
                self._child_failures[child_id] = failures
                self.wLog("child {} is unreachable ({}/{})".format(
                    child_id, failures, CHILD_DEAD_THRESHOLD))
                if failures >= CHILD_DEAD_THRESHOLD:
                    await self._remove_dead_child(child_id, key)

            # 已经从状态表中消失的子服务，清理其失败计数
            for child_id in list(self._child_failures):
                if child_id not in seen:
                    self._child_failures.pop(child_id, None)
        except Exception as e:
            self.eLog("child reaper failed: {}: {}".format(
                type(e).__name__, e))
        finally:
            self._reaping = False

    async def _remove_dead_child(self, child_id, key):
        """清理失效子服务：删除残留 unit 和状态表记录（保留应用文件）。"""
        self.wLog("removing dead child {}".format(child_id))
        try:
            if not close_service(child_id):
                self.eLog("failed to close dead child {}".format(child_id))
                return
        except Exception as e:
            self.eLog("close_service({}) failed: {}: {}".format(
                child_id, type(e).__name__, e))
            return
        if await self.delValue(key):
            self._child_failures.pop(child_id, None)
            self.wLog("dead child {} removed from state".format(child_id))
        else:
            self.eLog("failed to remove state of dead child {}".format(child_id))

    @ApiHandler.route("/get_children")
    async def _get_children(self, headers: dict, data: dict):
        ids = list(await self.getChildConfigs())
        self.iLog("{}::_get_children END {}".format(self.__class__.__name__, ids))
        return ids

    @ApiHandler.route("/start_child")
    async def _start_child(self, headers: dict, data: dict, *, deploying: bool = False):
        self.iLog("{}::_start_child BEG {}".format(self.__class__.__name__, data))
        if "id" not in data:
            self.eLog(f"Failed to start child, No id key in data {data}")
            return False

        child_id = data["id"]
        if not is_valid_service_id(child_id):
            self.eLog(f"Failed to start child, invalid id: {child_id!r}")
            return False

        if child_id == self._config.id:
            # 禁止重启当前服务自身。
            self.eLog(f"Failed to start child, id equals self: {child_id}")
            return False

        if child_id in self._starting_children:
            self.wLog(f"Child {child_id} is already starting")
            return False

        self._starting_children.add(child_id)
        try:
            return await self._start_child_service(child_id, data, deploying=deploying)
        finally:
            self._starting_children.remove(child_id)

    async def _start_child_service(self, child_id, data, *, deploying):
        value = await self.getChildConfig(child_id)
        if value is not None:
            if deploying:
                self.eLog(f"Failed to deploy child, service {child_id!r} is already registered")
                return False
            child_config = value_to_config(value)
        elif data.keys() == set(Config._fields):
            # 未登记的服务必须提供完整配置。
            child_config = self._make_child_config(**data)
        else:
            self.eLog(
                "Failed to start child, no stored config for {} and data is incomplete"
                .format(child_id))
            return False

        if not is_valid_service_id(child_config.id) \
                or not is_valid_child_app_name(child_config.app) \
                or not is_valid_port(child_config.port) \
                or child_config.port == self._config.port:
            self.eLog("Failed to start child, invalid config: {}".format(child_config))
            return False

        registration_key = None
        if deploying:
            registration_key = await self._register_child(config_to_dict(child_config))
            if not registration_key:
                self.eLog(f"Failed to register child {child_id}")
                return False

        opened = False
        ready = False
        try:
            parent_addr = self._child_proxy_base()
            opened = await self._ioloop.run_in_executor(None, open_service, child_config, parent_addr)
            if not opened:
                self.eLog(f"failed to start child {child_config}!")
                return False

            # socket activation 下端口提前监听，必须等 /get_info 确认就绪。
            child_addr = self.getLocalAddr(child_config.port)
            info = await tornado.gen.convert_yielded(self._wait_http_ready(
                child_addr, timeout=SERVICE_READY_TIMEOUT, service_id=child_id))
            if not isinstance(info, dict):
                self.eLog(f"child {child_addr} did not become ready in {SERVICE_READY_TIMEOUT}s")
                return False

            if value is None and not registration_key:
                expected = config_to_dict(child_config)
                if not await self._register_child(expected, accept_existing=True):
                    self.eLog(f"child {child_id} is running but its registration could not be confirmed")
                    return False
            ready = True
        finally:
            if not ready and value is None:
                await self._rollback_child_start(child_config, registration_key, opened)
        self.iLog(f"child {child_addr} is ready")

        # 启动孙服务：子服务刚启动时可能暂时不可达，失败只记录，不能让
        # 已经启动成功的本服务被误判为失败（否则调用方会清库/留下幽灵服务）。
        try:
            grand_children = await self.postJson(f"{child_addr}/get_children", {})
            if grand_children:
                for grand_child in grand_children:
                    res = await self.postJson(
                        f"{child_addr}/start_child", {"id": grand_child})
                    if res:
                        self.iLog("Successful start child {}".format(grand_child))
                    else:
                        self.eLog("Failed to start child {}".format(grand_child))
                    await tornado.gen.sleep(1)
        except Exception as e:
            self.eLog(
                "start grandchildren of {} via {} failed: {}: {}".format(
                    child_id, child_addr, type(e).__name__, e))

        rt = {"id": child_id, "pid": info.get("pid")}
        self.iLog("{}::start_child END {}".format(self.__class__.__name__, rt))
        return rt

    async def _rollback_child_start(self, config, registration_key, opened):
        if opened and not await self._ioloop.run_in_executor(None, close_service, config.id):
            self.eLog(f"Failed to remove systemd units after startup failure for {config.id}")
            if not registration_key and not await self._register_child(
                    config_to_dict(config), accept_existing=True):
                self.eLog(f"Failed to register child {config.id} for later cleanup")
            return

        if registration_key and not await self.delValue(registration_key):
            self.eLog(f"Failed to remove registration after startup failure for {config.id}")

    @ApiHandler.route("/upgrade_child")
    async def _upgrade_child(self, headers: dict, data: dict):
        """热升级子服务：systemd socket 保持监听，只重启服务进程。

        应用文件已更新到应用目录后调用；重启窗口内的新连接由 systemd
        socket 的内核队列接住，不会出现 connection refused。
        """
        self.iLog("{}::_upgrade_child BEG {}".format(self.__class__.__name__, data))
        if "id" not in data:
            self.eLog(f"Failed to upgrade child, No id key in data {data}")
            return False

        child_id = data["id"]
        if not is_valid_service_id(child_id):
            self.eLog(f"Failed to upgrade child, invalid id: {child_id!r}")
            return False
        if child_id == self._config.id:
            self.eLog("Failed to upgrade child, id equals self")
            return False

        value = await self.getChildConfig(child_id)
        if value is None:
            self.eLog(f"Failed to upgrade child, no config for {child_id}")
            return False
        child_config = value_to_config(value)

        if not is_valid_service_id(child_config.id) \
                or not is_valid_child_app_name(child_config.app) \
                or not is_valid_port(child_config.port):
            self.eLog("Failed to upgrade child, invalid config")
            return False

        old_pid = _service_pid(get_service_status(child_id))

        parent_addr = self._child_proxy_base()
        # upgrade_service 内部是同步 systemd 操作，放进线程池避免阻塞事件循环。
        if not await self._ioloop.run_in_executor(
                None, upgrade_service, child_config, parent_addr):
            self.eLog(f"Failed to upgrade child {child_id}")
            return False

        child_addr = self.getLocalAddr(child_config.port)
        info = await self._wait_http_ready(
            child_addr, timeout=60, exclude_pid=old_pid,
            service_id=child_id)
        if not isinstance(info, dict):
            self.eLog(f"child {child_id} did not become ready after upgrade")
            return False

        rt = {"id": child_id, "pid": info.get("pid"),
              "addr": info.get("addr")}
        self.iLog("{}::_upgrade_child END {}".format(self.__class__.__name__, rt))
        return rt

    async def _wait_http_ready(self, addr, timeout=60, exclude_pid=None,
                               service_id=None):
        """轮询 /get_info，直到服务可用（不用端口判断：socket 始终在监听）。

        exclude_pid 用于升级场景：旧进程在优雅退出期间仍可能响应 /get_info，
        必须等到 PID 变化，才说明新进程已经接管。
        service_id 非空时同时检查 systemd 状态；服务进入 failed 后立即返回，
        避免在应用加载失败时干等完整超时。
        只接受与 service_id 相符的实例响应。
        """
        deadline = time.time() + timeout
        last_status_check = 0.0
        loop = tornado.ioloop.IOLoop.current()
        while time.time() < deadline:
            if service_id and time.time() - last_status_check >= 2:
                last_status_check = time.time()
                try:
                    sts = await loop.run_in_executor(
                        None, get_service_status, service_id)
                except Exception:
                    sts = {}
                if sts.get("ActiveState") == "failed":
                    self.eLog(
                        f"service {service_id} failed while waiting for ready")
                    return None
            try:
                # 某些 HTTP 客户端（pycurl）在连接已排队、对端不响应时
                # request_timeout 不一定及时生效；这里再加一层硬超时，
                # 保证轮询间隔，避免热升级期间一直卡在旧连接上。
                probe = tornado.gen.convert_yielded(
                    self.postJson(f"{addr}/get_info", {}, timeout=3))
                try:
                    info = await tornado.gen.with_timeout(loop.time() + 3, probe)
                finally:
                    # with_timeout 不会取消原任务，下一轮探测前先等待它退出。
                    if probe.cancel():
                        try:
                            await probe
                        except CancelledError:
                            pass
            except Exception:
                info = None
            if isinstance(info, dict) and (service_id is None or info.get("id") == service_id):
                if exclude_pid is None or info.get("pid") != exclude_pid:
                    return info
            await tornado.gen.sleep(0.5)
        return None

    @ApiHandler.route("/stop_child")
    async def _stop_child(self, headers: dict, data: dict):
        self.iLog("{}::_stop_child BEG {}".format(self.__class__.__name__, data))
        if "id" not in data:
            self.eLog(f"Failed to stop child, No id key in data {data}")
            return False

        child_id = data["id"]
        if not is_valid_service_id(child_id):
            self.eLog(f"Failed to stop child, invalid id: {child_id!r}")
            return False

        if child_id == self._config.id:
            # 与 _start_child 一致：禁止停掉当前服务自身
            self.eLog(f"Failed to stop child, id equals self: {child_id}")
            return False

        record = (await self._child_records()).get(child_id)
        if record is None:
            self.eLog(f"Failed to stop child, service {child_id!r} is not registered")
            return False

        key, value = record
        child_addr = self.getLocalAddr(value.get("port"))
        try:
            grand_children = await self.postJson(f"{child_addr}/get_children", {})
        except Exception as e:
            # 子服务已停止/不可达：跳过孙服务处理，继续停服和清理
            self.wLog(f"get_children from {child_addr} failed: {e}")
            grand_children = None
        if grand_children:
            for grand_child in grand_children:
                res = await self.postJson(f"{child_addr}/stop_child", {"id":grand_child})
                if res:
                    self.iLog("Successful stop child {}".format(grand_child))
                else:
                    self.eLog("Failed to stop child {}".format(grand_child))
                    return False
                await tornado.gen.sleep(0.2)
            await tornado.gen.sleep(0.5)

        sts = get_service_status(child_id)
        pid = _service_pid(sts)
        self.iLog(f"service status: {sts}")

        # close systemed service
        if close_service(child_id):
            if await self.delValue(key):
                self.iLog(f"successfully rm value {child_id}")
            else:
                self.eLog(f"failed to rm value {child_id}!")
            rt = {"id": child_id, "pid": pid}
            self.iLog("{}::_stop_child END {}".format(self.__class__.__name__, rt))
            return rt
        else:
            self.eLog(f"failed to stop service {child_id}!")
            return False


    @ApiHandler.route("/deploy_child")
    async def _deploy_child(self, headers: dict, fdata: bytes, fname: str, fargs: dict):
        """
        一步部署并启动子服务。
        近支持直接上传文件: 传 fdata / fname / fargs
        参数:
          - fdata/fname/fargs: 与 /upload_app 一致，直接提供文件内容，且fargs中包含服务的 id & port。
        """
        self.iLog("{}::_deploy_child BEG".format(self.__class__.__name__))
        if fdata is None:
            self.eLog("Error: no app payload {}".format(fname))
            return False

        if fname is None:
            self.eLog("Error: no app name {}".format(fname))
            return False

        app_id = os.path.splitext(os.path.basename(fname))[0]
        if not is_valid_child_app_name(app_id):
            self.eLog("deploy_child: invalid app name in file name: {!r}".format(app_id))
            return False

        if fargs is None:
            self.eLog("Error: no fargs")
            return False

        if "id" not in fargs:
            self.eLog("deploy_child: miss 'id' in fargs {}".format(fargs))
            return False

        child_id = fargs["id"]
        if not is_valid_service_id(child_id):
            self.eLog("deploy_child: invalid id: {!r}".format(child_id))
            return False

        if "port" not in fargs:
            self.eLog("deploy_child: miss 'port' in fargs {}".format(fargs))
            return False

        if not is_valid_port(fargs["port"]):
            self.eLog("deploy_child: invalid port: {!r}".format(fargs["port"]))
            return False
        child_port = int(fargs["port"])

        # 服务自身的配置不在状态表中，重复性需先与自己比对
        if child_id == self._config.id:
            self.eLog("Error: duplicated id {}".format(child_id))
            return False
        if child_port == self._config.port:
            self.eLog("Error: duplicated port {}".format(child_port))
            return False

        values = await self.getChildConfigs()
        if child_id in values:
            self.eLog("Error: duplicated id {}".format(child_id))
            return False

        for value in values.values():
            if value["port"] == child_port:
                self.eLog("Error: duplicated port {}".format(child_port))
                return False

        try:
            installed = await self._install_app(
                fdata, fname, fargs, validate=True, install_dependencies=True)
        except AppDependencyError as e:
            self.eLog(f"Could not install dependencies for {app_id}: {e}")
            return False
        if not installed:
            self.eLog("Error: failed to upload app {}".format(app_id))
            return False


        child_config = self._make_child_config(
            app=app_id,
            id=child_id,
            port=child_port
        )

        try:
            rt = await self._start_child(headers, child_config._asdict(), deploying=True)
        except Exception as e:
            self.eLog("deploy_child: start {} raised {}: {}".format(
                child_id, type(e).__name__, e))
            return False

        if rt and isinstance(rt, dict):
            self.iLog("{}::_deploy_child END {}".format(self.__class__.__name__, rt))
            return True
        return False


    @ApiHandler.route("/clean_app")
    async def _clean_app(self, headers: dict, data: dict):
        self.iLog("{}::_clean_app BEG {}".format(self.__class__.__name__, data))
        if "app" not in data or not data["app"]:
            self.wLog(f"Miss app in data {data}")
            return False

        srvapp = data["app"]
        if not is_valid_app_name(srvapp):
            self.eLog(f"refuse to clean invalid app name: {srvapp!r}")
            return False
        if srvapp in RESERVED_APP_NAMES:
            self.wLog("refuse to clean spawner itself")
            return False

        try:
            pkgdir = app_realpath(srvapp)
            modfile = app_realpath(srvapp + ".py")
        except ValueError as e:
            self.eLog(f"refuse to clean app {srvapp!r}: {e}")
            return False

        if os.path.isdir(pkgdir):
            shutil.rmtree(pkgdir)
            self.iLog(f"directory {pkgdir} is deleted")
        elif os.path.isfile(modfile):
            os.remove(modfile)
            self.iLog(f"file {modfile} is deleted")
        else:
            self.iLog(f"file {modfile} doesnt exist")

        # 清掉已加载的模块（含子模块），下次导入时重新读文件。
        prefix = service_module_name(srvapp)
        for name in list(sys.modules):
            if name == prefix or name.startswith(prefix + "."):
                del sys.modules[name]
        sys.modules.pop("test", None)

        self.iLog("{}::_clean_app END".format(self.__class__.__name__))
        return True


    @ApiHandler.route("/download_app")
    async def _download_app(self, headers: dict, data: dict):
        self.iLog("{}::_download_app BEG {}".format(self.__class__.__name__, data))
        if "app" not in data or not data["app"]:
            self.wLog(f"Miss app in data {data}")
            return False
        srvapp = data["app"]
        if not is_valid_app_name(srvapp):
            self.eLog(f"refuse to download invalid app name: {srvapp!r}")
            return False

        try:
            pkgdir = app_realpath(srvapp)
            modfile = app_realpath(srvapp + ".py")
            zippath = app_realpath(srvapp + ".zip")
        except ValueError as e:
            self.eLog(f"refuse to download app {srvapp!r}: {e}")
            return False

        if os.path.isdir(pkgdir):
            try:
                zip_folder(pkgdir, zippath, ["__pycache__", ".git", "logs"])
                self.iLog(f"directory {pkgdir} is zipped to {zippath}")
                with open(zippath, 'rb') as f:
                    fdata = f.read()
                self.dLog("{}::_download_app END {}".format(self.__class__.__name__, os.path.basename(zippath)))
                return (fdata, os.path.basename(zippath))
            finally:
                if os.path.exists(zippath):
                    os.unlink(zippath)
        elif os.path.isfile(modfile):
            self.iLog(f"file {modfile} is found")
            with open(modfile, 'rb') as f:
                fdata = f.read()
            self.dLog("{}::_download_app END {}".format(self.__class__.__name__, os.path.basename(modfile)))
            return (fdata, os.path.basename(modfile))
        else:
            self.wLog(f"file {modfile} doesnt exist")
        self.iLog("{}::_download_app END".format(self.__class__.__name__))
        return False


    @ApiHandler.route("/upload_app")
    async def _upload_app(self, headers: dict, fdata: bytes, fname: str, fargs: dict):
        # /upload_app 是通用上传接口，保持原有 4 参数签名；
        # 需要校验/回滚的创建、升级、部署走 _install_app(validate=True)。
        return await self._install_app(
            fdata, fname, fargs, validate=False)

    async def _install_app(self, fdata: bytes, fname: str, fargs: dict,
                              validate: bool = False,
                              expected_class: str = None,
                              install_dependencies: bool = False):
        self.iLog("{}::_install_app BEG {} {} {}".format(self.__class__.__name__, len(fdata), fname, fargs))
        fname = os.path.basename(fname)          # ← 入口统一 sanitize
        stem, ext = os.path.splitext(fname)
        ext = ext.lower()
        if not is_valid_app_name(stem):
            self.eLog(f"refuse to upload invalid app name: {fname!r}")
            return False
        if ext not in (".py", ".zip"):
            self.eLog(
                f"refuse to upload unsupported app file: {fname!r} "
                f"(expect .py or .zip)")
            return False

        try:
            pkgdir = app_realpath(stem)
            modfile = app_realpath(stem + ".py")
        except ValueError as e:
            self.eLog(f"refuse to write app {fname!r}: {e}")
            return False

        # 统一安装为同名包目录：
        #   - 单文件模块保留在包内，由生成的 __init__.py 暴露入口；
        #   - zip 必须提供 <stem>/__init__.py。
        # 先写 staging，再整体覆盖目的目录，避免 .py 与同名目录互相遮蔽。
        try:
            staging = _stage_app_package(stem, ext, fdata)
        except (ValueError, zipfile.BadZipFile, OSError) as e:
            self.eLog(f"refuse app {fname!r}: {e}")
            return False

        staged = os.path.join(staging, stem)
        backup_dir = None
        backups = {}
        package_installed = False
        preserve_backup = False

        try:
            if install_dependencies:
                loop = tornado.ioloop.IOLoop.current()
                await loop.run_in_executor(None, _install_app_dependencies, staged)
            if ext == ".zip":
                _normalize_package_exports(staged, stem)

            existing = [(path, name) for path, name in ((pkgdir, stem), (modfile, stem + ".py"))
                        if os.path.exists(path)]
            if existing:
                backup_dir = tempfile.mkdtemp(
                    prefix=".xspawner-old-", dir=os.path.realpath(APP_DIR))
                for path, name in existing:
                    backup = os.path.join(backup_dir, name)
                    os.replace(path, backup)
                    backups[path] = backup

            os.replace(staged, pkgdir)
            package_installed = True

            if validate:
                new_cls = _app_class_available(stem)
                if new_cls is None:
                    raise ValueError("no Manager class")
                if expected_class and new_cls.__name__ != expected_class:
                    raise ValueError(f"class name mismatch: old={expected_class} new={new_cls.__name__}")
        except AppDependencyError:
            raise
        except Exception as e:
            try:
                if package_installed:
                    shutil.rmtree(pkgdir)
                for path, backup in backups.items():
                    os.replace(backup, path)
            except Exception:
                preserve_backup = bool(backups)
                self.eLog(f"restore app {stem} failed: {traceback.format_exc()}")
                if preserve_backup:
                    self.eLog(f"app {stem} backup retained at {backup_dir}")
            self.eLog(
                "install app package {} failed: {}: {}".format(
                    pkgdir, type(e).__name__, e))
            return False
        finally:
            shutil.rmtree(staging, ignore_errors=True)
            if backup_dir and not preserve_backup:
                shutil.rmtree(backup_dir, ignore_errors=True)

        self.iLog(f"installed app package {pkgdir}")
        self.iLog("{}::_install_app END".format(self.__class__.__name__))
        return True


    @ApiHandler.route("/test_child")
    async def _test_child(self, headers: dict, data: dict):
        self.iLog("{}::_test_child BEG {}".format(self.__class__.__name__, data))
        if "app" not in data \
        or "port" not in data \
        or "id" not in data:
            self.wLog(f"Miss app or port or id in data: {data}")
            return True

        if not is_valid_child_app_name(data["app"]) \
                or not is_valid_service_id(data["id"]) \
                or not is_valid_port(data["port"]):
            self.eLog(f"invalid app/id/port in data: {data}")
            return False

        try:
            test_dir = app_realpath(data["app"], "tests")
        except ValueError as e:
            self.eLog(f"invalid test dir: {e}")
            return False
        self.iLog("test_dir: {}".format(test_dir))
        if os.path.isdir(test_dir):
            await tornado.gen.sleep(1)
            if is_port_used(data["port"]):
                def run_tests():
                    loader = unittest.TestLoader()
                    suite = loader.discover(start_dir=test_dir, top_level_dir=test_dir)
                    runner = unittest.TextTestRunner(failfast=True)
                    return runner.run(suite)

                # 在线程池里跑 unittest：同步测试会阻塞 Tornado 事件循环，
                # 使 PyWebIO 页面在整个测试期间无法渲染任何输出。
                loop = tornado.ioloop.IOLoop.current()
                result = await loop.run_in_executor(None, run_tests)
                self.iLog("unittest result {}".format(result))
                if result.errors or result.failures:
                    self.eLog("unittest upon service {}={} failed.".format(data["app"], data["id"]))
                    return False
                else:
                    self.iLog("unittest passed.")
            else:
                self.wLog("service <:{}> is not running.".format(data["port"]))
                return False
        else:
            self.wLog("no unittest case.")
        self.iLog("{}::_test_child END".format(self.__class__.__name__))
        return True

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._child_registration_lock = tornado.locks.Lock()
        self._starting_children = set()
        self._child_failures = {}
        self._reaping = False
        self._port_cache = OrderedDict()
        self._port_cache_counters = None


##############################################################################
# Functions
##############################################################################

# Keep existing apps that import the former base class working.
Spawner = Manager


def js_to_dict(js):
    return tornado.escape.json_decode(js)


def dict_to_js(dt):
    return tornado.escape.json_encode(dt)


def _is_loopback_url(url: str) -> bool:
    """URL 是否指向本机环回地址。

    ⚠️ 安全假设：url 应由内部代码构造，不应直接透传用户输入。
    本函数仅用于决定是否关闭证书校验，不是 SSRF 防护。

    注：0.0.0.0 不在 loopback 范围（is_loopback=False），
    访问 https://0.0.0.0:port 时证书 SAN 不匹配、严格校验会失败，
    符合预期。
    """
    try:
        host = urlparse(url).hostname or ""
    except Exception:
        return False
    if not host:
        return False
    if host == "127.0.0.1":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _validate_cert_for(url: str) -> bool:
    """内部调用（环回地址）关闭校验；外部调用严格校验。"""
    return not _is_loopback_url(url)


def _preview(body, limit: int = 200) -> bytes:
    """安全截取响应体片段，用于日志。body 可能为 None。"""
    return body[:limit] if body else b""


async def postAsync(url, headers, body, timeout: float = HTTP_REQUEST_TIMEOUT):
    """POST 请求，返回 parse_reply 的结果。

    参数:
      - timeout: 整个请求的超时（秒），默认 HTTP_REQUEST_TIMEOUT，
                 必须不小于子服务就绪等待（SERVICE_READY_TIMEOUT）

    返回:
      - dict/其他  成功（HTTP 200）

    失败时（非 200、解析失败、网络异常等）抛出 Exception。
    """
    # 使用 Tornado 全局单例（IOLoop 级别），复用连接池；
    # 依赖 xspawner 全局单 IOLoop 假设。
    client = tornado.httpclient.AsyncHTTPClient()
    try:
        res = await client.fetch(
            url, method="POST", headers=headers, body=body,
            validate_cert=_validate_cert_for(url),
            raise_error=False,        # 显式关闭：让下方 if res.code 生效
            request_timeout=timeout,
        )
    except Exception as e:
        raise Exception(f"postAsync {url}: {type(e).__name__}: {e}")

    if res.code != 200:
        raise Exception(f"postAsync {url}: HTTP {res.code}, "
                       f"body={_preview(res.body)!r}")

    try:
        return parse_reply(res)
    except Exception as e:
        raise Exception(f"postAsync {url}: parse_reply failed: "
                     f"{type(e).__name__}: {e}; "
                     f"body={_preview(res.body)!r}")
