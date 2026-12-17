# -*- coding: utf-8 -*-
# Copyright © 2025 Song Feng.

##############################################################################
# Libraries
##############################################################################

import io
import contextlib
import ast
import importlib
import inspect
import json
import html
import os
import sys
import shutil
import traceback
import tempfile
import zipfile
from urllib.parse import urlsplit

from pywebio import *
from pywebio.input import *
from pywebio.output import *
from pywebio.pin import *
from pywebio.session import *
from pywebio.utils import *
import tornado.gen
from tortoise import Tortoise
import tornado.ioloop

from xspawner.service import get_service_status_text_async
from xspawner.xspawner import (
    AppDependencyError, Manager, UiHandler, _get_script_requirements,
    _install_requirements,
)
from xspawner.log import LEVELS #NOQA
from xspawner.misc import trim_code, filter_logs, delete_file, get_similar_cls, is_port_used # NOQA
from xspawner.misc import service_module_name
from xspawner.constants import * # NOQA
from xspawner.validation import is_valid_app_name, RESERVED_APP_NAMES

##############################################################################
# Constants
##############################################################################

ADMIN_HOME_PATH = "/admin"

# UI 查询子服务元数据（/get_info、/get_config）的超时（秒）。
# 子服务可能已停止/失联，不能因为一次查询让整个首页卡住。
UI_QUERY_TIMEOUT = 5

CSS = """
.markdown-table-container {
    border: 1px solid #ddd;
    border-radius: 4px;
    margin: 15px 0;
    box-shadow: 0 1px 1px rgba(0,0,0,0.05);
    background: white;
}
.markdown-table-title {
    padding: 12px 15px;
    margin: 0;
    border-bottom: 1px solid #eee;
    font-size: 16px;
    font-weight: 600;
    color: #333;
    background-color: #f8f9fa;
}
.markdown-table-container table {
    width: 100%;
    border-collapse: collapse;
    margin: 0;
}
.markdown-table-container th {
    padding: 12px 15px;
    text-align: left;
    background-color: #f8f9fa;
    border-bottom: 2px solid #eee;
    color: #666;
}
.markdown-table-container td {
    padding: 12px 15px;
    border-bottom: 1px solid #eee;
    color: #444;
}
.markdown-table-container tr:last-child td {
    border-bottom: none;
}
"""

# HTML 转义
_esc = lambda s: html.escape(str(s), quote=True)


##############################################################################
# Classes
##############################################################################

class Administrator(Manager): # NOQA

    def __init__(self, *, config, **kwargs):
        if config.parent:
            raise ValueError("Administrator can only run as a root service")
        super().__init__(config=config, **kwargs)

    # ---------------- 辅助：配置弹窗 ----------------
    async def _show_config_popup(self, srv_id):
        """
        点击"配置"列按钮时弹出该服务的 JSON 配置。
        - 主服务：直接取 self._config._asdict()
        - 子服务：通过 POST /get_config 获取
        """
        if srv_id == self._config.id:
            # 主服务：内存里已有
            data = self._config._asdict()
        else:
            value = await self.getChildConfig(srv_id)
            if value is None:
                toast(f'服务 {srv_id} 不存在', color='error')
                return
            child_addr = self.getLocalAddr(value.get("port"))
            try:
                data = await self.postJson(
                    f"{child_addr}/get_config", {},
                    timeout=UI_QUERY_TIMEOUT)
            except Exception as e:
                self.eLog(f"get_config from {child_addr} failed: {e}")
                toast('获取配置失败', color='error')
                return
            if not isinstance(data, dict):
                toast('配置格式无效', color='error')
                return

        json_str = json.dumps(data, indent=4, ensure_ascii=False)
        with popup(f'配置 - {srv_id}', closable=True):
            put_code(json_str, language='json')


    # ---------------- 辅助：状态弹窗 ----------------
    async def _show_status_popup(self, srv_id):
        """点击"状态"列按钮时弹出该服务的 status 文本。"""
        try:
            text = await get_service_status_text_async(srv_id, lines=20)
        except Exception as e:
            self.eLog(f"get status for {srv_id} failed: {e}")
            text = f"获取状态失败: {e}"
        if not text:
            text = "(无输出)"
        with popup(f'状态 - {srv_id}', closable=True):
            put_code(text, language='text')


    @UiHandler.route(ADMIN_HOME_PATH)
    @config(theme="yeti")
    async def _(self):
        set_env(title="首页", output_animation=False)
        put_html(f'<style>{CSS}</style>')
        tab_title = """
        <div class="markdown-table-container">
            <div class="markdown-table-title">{}</div>
        </div>
        """

        put_html(tab_title.format("服务"))

        # ---- 收集主服务 + 子服务数据 ----
        rows = []
        origin = info.origin

        def display_addr(addr):
            if not isinstance(addr, str) or not addr.strip() or addr == "-":
                return "-"
            if origin.startswith(("http://", "https://")):
                return origin + urlsplit(addr).path
            return addr

        # 主服务本身作为第一行
        rows.append({
            "id":   self._config.id,
            "cls":  self.getClassName(),
            "vsn":  self.getVersion(),
            "pid":  self.getPid(),
            "time": self.getPidTime(),
            "addr": display_addr(f"{self.getAddr()}{ADMIN_HOME_PATH}"),
        })

        # 子服务信息并发查询：某个子服务已停止/失联时只影响它自己那行，
        # 避免首页在渲染表格前被一个死服务阻塞。
        children = await self.getChildConfigs()
        has_proxy = bool(self._child_proxy_base())

        async def _child_row(child_id, value):
            child_addr = self.getLocalAddr(value.get("port"))
            try:
                info = await self.postJson(
                    f"{child_addr}/get_info", {},
                    timeout=UI_QUERY_TIMEOUT)
            except Exception as e:
                self.eLog("get_info from {} failed: {}".format(child_addr, e))
                info = None
            if not isinstance(info, dict):
                info = {}
            return {
                "id":   child_id,
                "cls":  info.get("class", "-"),
                "vsn":  info.get("vsn", "-"),
                "pid":  info.get("pid", "-"),
                "time": info.get("start_time", "-"),
                "addr": display_addr(info.get("addr")) if has_proxy else "-",
            }

        if children:
            rows.extend(await tornado.gen.multi([
                _child_row(cid, value) for cid, value in children.items()
            ]))

        # ---- 构造表格 ----

        table = []
        # 表头
        table.append([
            put_html("<b>标识</b>"),
            put_html("<b>类型</b>"),
            put_html("<b>版本</b>"),
            put_html("<b>进程</b>"),
            put_html("<b>时间</b>"),
            put_html("<b>配置</b>"),
            put_html("<b>状态</b>"),
            put_html("<b>地址</b>"),
        ])

        for idx, r in enumerate(rows):
            srv_id = r["id"]

            is_main = (idx == 0)                # 第一行是主服务
            id_display = f'{_esc(srv_id)}' if is_main else _esc(srv_id)

            addr = r.get("addr")
            if addr == "-":
                address_link = put_text("-")
            else:
                address_link = put_link(addr, url=addr if is_main else f"{addr}/")

            table.append([
                put_html(id_display),
                put_text(str(r["cls"])),
                put_text(str(r["vsn"])),
                put_text(str(r["pid"])),
                put_text(str(r["time"])),
                put_buttons(
                    [{"label": "查看", "value": "config"}],
                    small=True, outline=True,
                    onclick=lambda _v, s=srv_id: self._show_config_popup(s),
                ),
                put_buttons(
                    [{"label": "查看", "value": "status"}],
                    small=True, outline=True,
                    onclick=lambda _v, s=srv_id: self._show_status_popup(s),
                ),
                address_link,
            ])

        put_table(table)

        put_html(tab_title.format("操作"))
        funcs = [
            {"name": "启动服务", "url": "./start"},
            {"name": "更新服务", "url": "./upgrade"},
            {"name": "停止服务", "url": "./stop"},
            {"name": "查看日志", "url": "./trace"},
            {"name": "调试接口", "url": "./debug"},
        ]
        funcs_text = "\n".join(
            f"- [{item['name']}]({item['url']})" for item in funcs
        )
        put_markdown(funcs_text)


    @UiHandler.route("/start")
    @config(theme="yeti")
    async def _start(self):
        self.iLog("{}::_start BEG".format(self.__class__.__name__))
        set_env(title="启动服务", output_animation=False)
        put_html(f'<style>{CSS}</style>')
        data = await input_group(
            "启动服务",
            [
                input(
                    label="名称",
                    name="id",
                    type=TEXT,
                    placeholder="输入一个新的服务名称(以英文字母开头，由英文字母和数字组成，不允许包含空格或奇异字符)",
                    required=True
                ),
                input(
                    label="端口",
                    name="port",
                    type=NUMBER,
                    placeholder="输入一个可用的端口号(大于1000但小于65536的数字)",
                    required=True
                ),
                select(
                    label="日志级别",
                    name="severity",
                    options=list(LEVELS.keys()),
                    type=TEXT,
                    required=False
                ),
                file_upload(
                    label="应用源码",
                    name="source",
                    accept=[".py", ".zip"],
                    multiple=False,
                    max_size="10M",
                    placeholder="选择 Python 源文件（.py）或 ZIP 应用包（.zip）",
                    help_text="支持拖拽文件到此区域",
                    required=True
                ),
                textarea(
                    label="附加信息",
                    name="additional",
                    rows=5,
                    placeholder='可选，任意字符串',
                    help_text="可选。原样透传给子服务",
                    required=False
                )
            ]
        )

        if " " in data["id"]:
            put_error('Blank space is not allowed in id')
            return

        if data["port"] < 1000 or data["port"] > 65535:
            put_error('Invalid port number <1000 or > 65535')
            return

        if not data["source"]:
            put_error('No uploaded source file')
            return
        
        source = data["source"]
        srvname = data["id"]
        srvport = data["port"]
        srvseverity = data["severity"] or "info"
        additional_raw = data.get("additional") or ""

        if srvname and await self.getChildConfig(srvname):
            put_error('Repeated service id {}!'.format(srvname))
            return

        if srvport:
            if is_port_used(srvport):
                put_error('Port has been used {}!'.format(srvport))
                return

        try:
            target_fname = _get_app_upload_target(source)
        except ValueError as e:
            put_error(str(e))
            return
        stem = os.path.splitext(target_fname)[0]

        put_info("正在上传并安装应用 {} ...".format(stem))
        try:
            uploaded = await self._install_app(
                source["content"], target_fname, {}, validate=True, install_dependencies=True)
        except AppDependencyError as e:
            self.eLog(f"Could not install dependencies for {target_fname}: {e}")
            put_error(f"安装应用依赖失败：{e}")
            return
        except Exception as e:
            self.eLog("upload app {} failed: {}: {}".format(
                target_fname, type(e).__name__, e))
            put_error("Failed to upload app {}".format(stem))
            return
        if not uploaded:
            put_error("Failed to upload app {}".format(stem))
            return

        pkgfname = os.path.join(APP_DIR, stem)
        srvcls = _get_app_class(stem)
        if not srvcls:
            put_error('No required service class in package {}!'.format(pkgfname))
            self.eLog('No required service class in package {}!'.format(pkgfname))
            return

        # 补充ORM模型
        try:
            Tortoise.init_models([srvcls.__module__], "models")
        except Exception as e:
            self.eLog("Tortoise.init_models failed: {}: {}".format(type(e).__name__, e))

        # start child and get its pid
        child_config = self._make_child_config(
            id=srvname,
            app=stem,
            port=srvport,
            log=True,
            severity=srvseverity,
            additional=additional_raw,
        )._asdict()

        put_info("应用已安装，正在启动服务 {} (端口 {}) ...".format(srvname, srvport))
        res = await self._start_child(None, child_config)

        if res:
            # set environment variables for unittest
            os.environ["SERVER"] = self.getLocalAddr(srvport)

            # check unittest
            put_info("服务已启动，正在运行应用测试 ...")
            if not await self._test_child(None, child_config):
                put_error("Unittest failed!")
                if is_port_used(srvport):
                    if await self._stop_child(None, {"id": srvname}):
                        put_warning("service {} was stopped.".format(srvname))
                        if stem != ADMINISTRATOR:
                            if await self._clean_app(None, {"app": stem}):
                                put_info("App {} was cleaned.".format(stem))
                return
            put_success("Service {} started successfully on port {}.".format(srvname, srvport))
            self.iLog("{}::_start END".format(self.__class__.__name__))
        else:
            put_error("Failed to start service {}.".format(srvname))


    @UiHandler.route("/upgrade")
    @config(theme="yeti")
    async def _upgrade(self):
        """选择已登记的子服务并上传新应用源码，触发热更新。"""
        self.iLog("{}::_upgrade BEG".format(self.__class__.__name__))
        set_env(title="更新服务", output_animation=False)
        put_html(f'<style>{CSS}</style>')

        children = sorted(await self.getChildConfigs())
        if not children:
            put_info("当前没有已登记的子服务可更新。")
            put_link("返回首页", url=f".{ADMIN_HOME_PATH}")
            return

        data = await input_group(
            "更新服务",
            [
                select(
                    label="名称",
                    name="id",
                    options=children,
                    required=True,
                    help_text="只能选择已经登记过的子服务",
                ),
                file_upload(
                    label="应用源码",
                    name="source",
                    accept=[".py", ".zip"],
                    multiple=False,
                    max_size="10M",
                    placeholder="选择新的 Python 源文件（.py）或 ZIP 应用包（.zip）",
                    help_text="上传后会覆盖该服务的应用并触发热更新",
                    required=True,
                ),
            ]
        )

        if not data:
            return

        srv_id = (data.get("id") or "").strip()
        # PyWebIO 的 select 可能把字符串值按 JSON 编码成带引号的形式
        if len(srv_id) >= 2 and srv_id[0] == srv_id[-1] == '"':
            srv_id = srv_id[1:-1]
        if srv_id not in children:
            put_error("请选择已登记的服务")
            return

        source = data.get("source")
        if not source:
            put_error("请上传应用源码")
            return
        value = await self.getChildConfig(srv_id)
        if value is None:
            put_error("服务 {} 的登记信息不存在".format(srv_id))
            return
        app = value.get("app") or ""
        if not is_valid_app_name(app):
            put_error("服务 {} 的应用名无效".format(srv_id))
            return
        if app in RESERVED_APP_NAMES:
            put_error("不能更新系统保留应用 {}".format(app))
            return
        try:
            target_fname = _get_app_upload_target(source, expected_app=app)
        except ValueError as e:
            put_error(str(e))
            return

        # 更新必须保持同一个类名，避免同名应用下服务类型被悄悄替换。
        old_class = None
        child_addr = self.getLocalAddr(value.get("port"))
        try:
            info = await _await_page_io(self.postJson(
                "{}/get_info".format(child_addr), {},
                timeout=UI_QUERY_TIMEOUT))
            if isinstance(info, dict):
                old_class = info.get("class")
        except Exception as e:
            self.wLog("get_info from {} failed: {}".format(child_addr, e))
        if not old_class:
            old_cls = _get_app_class(app)
            if old_cls is not None:
                old_class = old_cls.__name__
        if not old_class:
            put_error("无法确定服务 {} 当前类名，拒绝更新".format(srv_id))
            return

        put_info("正在上传应用源码并更新 {} ...".format(srv_id))
        try:
            installed = await _await_page_io(self._install_app(
                source["content"], target_fname, {},
                validate=True, expected_class=old_class, install_dependencies=True))
            if not installed:
                put_error(
                    "应用上传失败：新应用必须导出与当前服务相同的类名 {}".format(
                        old_class))
                return
            put_info("应用已安装，正在热升级服务 {} ...".format(srv_id))
            res = await _await_page_io(self._upgrade_child(None, {"id": srv_id}))
        except AppDependencyError as e:
            self.eLog(f"Could not install dependencies for {target_fname}: {e}")
            put_error(f"安装应用依赖失败：{e}")
            return
        except Exception as e:
            self.eLog(traceback.format_exc())
            put_error("更新失败: {}: {}".format(type(e).__name__, e))
            return

        if not res:
            put_error("服务 {} 更新失败，请查看日志".format(srv_id))
            return

        pid = res.get("pid") if isinstance(res, dict) else "-"
        put_success("服务 {} 更新成功，新进程 PID: {}。".format(srv_id, pid))
        self.iLog("{}::_upgrade END".format(self.__class__.__name__))

    @UiHandler.route("/stop")
    @config(theme="yeti")
    async def _stop(self):

        children = list(await self.getChildConfigs())
        def select_service(set_value):
            def set_value_and_close_popup(v):
                set_value(v)
                close_popup()
            with popup('选择已运行的服务'):
                put_buttons(children, onclick=set_value_and_close_popup, outline=True)

        self.iLog("{}::_stop BEG".format(self.__class__.__name__))
        set_env(title="停止服务", output_animation=False)
        put_html(f'<style>{CSS}</style>')
        data = await input_group(
            "停止服务",
            [
                input(
                    label="名称",
                    name="id",
                    type=TEXT,
                    placeholder="输入已运行的服务名称",
                    action=("现有服务", select_service),
                    required=False
                )
            ]
        )

        if not data["id"]:
            put_error("Please input a service id")
            return

        if data["id"] == self._config.id:
            put_error("Cannot stop the current service itself")
            return

        value = await self.getChildConfig(data["id"])
        if value is None:
            put_error("Service '{}' not found".format(data["id"]))
            return

        srvname = data["id"]
        srvport = value.get("port")
        srvpid = "-"

        # 子服务可能已经停止：拿不到 /get_info 时仍继续停服和移除登记。
        if srvport:
            srvaddr = self.getLocalAddr(srvport)
            try:
                res = await self.postJson(
                    f"{srvaddr}/get_info", {},
                    timeout=UI_QUERY_TIMEOUT)
            except Exception as e:
                self.wLog(f"get_info from {srvaddr} failed: {e}")
                res = None
            if isinstance(res, dict):
                srvpid = res.get("pid") or "-"
            else:
                put_warning("Service {} is unreachable, stop it directly.".format(srvname))
        else:
            put_warning("Service {} has no port in config, stop it directly.".format(srvname))

        put_info("Service <{} :{}> will be stopped.".format(srvname, srvpid))
        try:
            stopped = await self._stop_child(None, {"id": srvname})
        except Exception as e:
            self.eLog(f"stop child {srvname} failed: {e}")
            put_error("Failed to stop service {}: {}".format(srvname, e))
            return
        if not stopped:
            put_error("Failed to stop service {}".format(srvname))
            return

        put_success("Service <{} :{}> is stopped.".format(srvname, srvpid))
        self.iLog("{}::_stop END".format(self.__class__.__name__))


    @UiHandler.route("/trace")
    @config(theme="yeti")
    async def _trace(self):
        set_env(title="查看日志", output_animation=False)
        logfile = self.getLogFile()
        if not os.path.isfile(logfile):
            return
        try:
            filter_logs(logfile, 2) # preserve 2 hours
            if not os.path.isfile(logfile):
                # filter_logs 在日志全部过期时会删除文件
                put_text("(无日志)")
                return
            # 日志可能含非 UTF-8 字节：errors="replace" 保证页面不会因解码失败而报错
            with open(logfile, 'r', encoding='utf-8', errors='replace') as f:
                text = f.read()
        except (OSError, UnicodeError) as e:
            self.eLog(f"read log file {logfile} failed: {e}")
            put_error("读取日志失败: {}".format(e))
            return

        put_markdown("```log\n" + text + "\n```")


    async def _run_debug_code(self, code):
        """安装脚本依赖并执行调试代码，捕获 print 输出。"""
        self.iLog("_debug_code BEG")
        output_buffer = io.StringIO()
        try:
            compiled = compile(
                code, "<debug>", "exec",
                flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT,
            )
            requirements = _get_script_requirements(code, "<debug>")
            if requirements:
                def install_dependencies():
                    # PyWebIO 通过 Future.result() 恢复会话，在线程中捕获安装异常。
                    try:
                        _install_requirements(requirements)
                    except Exception as e:
                        return e
                    return None

                loop = tornado.ioloop.IOLoop.current()
                error = await loop.run_in_executor(None, install_dependencies)
                if error is not None:
                    raise error

            # 构造统一的执行命名空间：
            #   - 用 dict(globals()) 而不是直接 globals()，避免多次调试累积污染 administrator 模块的全局命名空间
            #   - 以 administrator 模块的 globals 为基础（保证 put_text / put_code /
            #     tornado 等已导入的名字可用，保持调试体验）
            #   - 让 eval 的 globals 与 locals 指向同一个 dict，这样顶层
            #     import / def 的绑定与函数体 LOAD_GLOBAL 查的是同一处，
            #     避免 "顶层 import 在函数里 NameError"
            #   - 可选：把 self 也放进去，方便调试时直接调用实例方法
            ns = dict(globals())
            ns["self"] = self

            with contextlib.redirect_stdout(output_buffer):
                result = eval(compiled, ns, ns)
                if inspect.iscoroutine(result):
                    await result
        except AppDependencyError as e:
            self.eLog(f"Could not install debug dependencies: {e}")
            put_error(f"调试依赖安装失败：{e}")
            return
        except Exception as e:
            e_str = "Exception: {}\n{}".format(str(e), traceback.format_exc())
            self.eLog(e_str)
            put_error("出错")
            put_code(e_str, language='text')
            return

        printed = output_buffer.getvalue()
        if printed:
            put_markdown("***\n输出")
            put_code(printed, language='text')

        self.iLog("_debug_code END")


    @UiHandler.route("/debug")
    @config(theme="yeti")
    async def _debug(self):
        # 关闭输入面板固定：让表单留在页面流中，输出才能显示在它下方
        set_env(title="调试接口", output_animation=False, input_panel_fixed=False)

        # PyWebIO 默认把输入卡片放在输出区之后（页面底部）。把输入区移到输出区
        # 之前，使表单固定在页面上方、调试结果落在“调试接口”块的下方。
        run_js("""
            (function () {
                var out = document.getElementById('output-container');
                var inp = document.getElementById('input-container');
                if (out && inp && out.parentNode === inp.parentNode) {
                    out.parentNode.insertBefore(inp, out);
                }
            })();
        """)

        put_scope("form_scope")
        put_scope("result_scope")

        data = {'code': ''}
        while True:
            with use_scope("form_scope", clear=True):
                data = await input_group(
                    "调试接口",
                    [
                        textarea(
                            label='代码',
                            name='code',
                            value=data["code"],
                            help_text="渲染 PyWebIO 元素；支持顶层 await / async 代码；"
                                      "显示 print 输出；提供 self 调用；"
                                      "支持 PEP 723 依赖声明和拖拽文件到代码块",
                            rows=25,
                            code={
                                "mode": "python",
                                "theme": "idea",
                                "lineNumbers": True,
                                "indentUnit": 4,
                            },
                        ),
                        actions(
                            name='action',
                            buttons=[
                                {'label': '提交', 'value': 'submit', 'color': 'primary'},
                                {'label': '修剪', 'value': 'trim',   'color': 'secondary'},
                                {'label': '重置', 'value': 'reset',  'color': 'warning'},
                            ],
                        ),
                    ],
                )

                if not data:
                    return

                action = data.get('action')
                if action == 'trim':
                    data['code'] = trim_code(data['code'])
                    continue
                if action == 'reset':
                    data['code'] = ""
                    continue

            # 表单作用域已退出：结果写到独立的 result_scope，
            # 不会被下一轮的表单重绘清除；代码只在当前会话内执行。
            with use_scope("result_scope", clear=True):
                await self._run_debug_code(data['code'])



##############################################################################
# Functions
##############################################################################

async def _await_page_io(operation):
    """Run I/O in a Tornado task and raise its errors inside the page coroutine."""
    async def run():
        try:
            return await operation, None
        except Exception as error:
            return None, error

    # PyWebIO calls Future.result() before resuming the page coroutine.
    result, error = await tornado.gen.convert_yielded(run())
    if error is not None:
        raise error
    return result


def _get_app_upload_target(source, expected_app=None):
    """获取传给安装器的规范文件名，ZIP 的应用名取自归档目录。"""
    fname = os.path.basename(source.get("filename") or "")
    stem, ext = os.path.splitext(fname)
    ext = ext.lower()
    if ext not in (".py", ".zip"):
        raise ValueError("应用源码文件扩展名必须为 .py 或 .zip")

    content = io.BytesIO(source["content"])
    if ext == ".py":
        if zipfile.is_zipfile(content):
            raise ValueError("ZIP 应用包的文件扩展名必须为 .zip")
        return "{}.py".format(expected_app or stem)

    try:
        with zipfile.ZipFile(content) as archive:
            packages = set()
            for entry in archive.namelist():
                package, _, path = entry.partition("/")
                if path == "__init__.py":
                    packages.add(package)
    except zipfile.BadZipFile as e:
        raise ValueError("请上传有效的 ZIP 应用包（.zip）") from e

    if len(packages) != 1:
        raise ValueError("ZIP 必须包含且仅包含一个顶层应用入口 <应用名>/__init__.py")
    package = packages.pop()
    if not is_valid_app_name(package):
        raise ValueError("ZIP 内的应用目录名无效")
    if expected_app is not None and package != expected_app:
        raise ValueError("ZIP 内的应用目录名 {} 必须与服务的应用名 {} 一致".format(
            package, expected_app))
    return "{}.zip".format(package)


def _get_app_class(stem, class_name="Manager"):
    """重新导入刚安装的 <stem>/ 包，返回其中的 Manager 类。"""
    importlib.invalidate_caches()
    mod_name = service_module_name(stem)
    for name in list(sys.modules):
        if name == mod_name or name.startswith(mod_name + "."):
            sys.modules.pop(name, None)
    return get_similar_cls(mod_name, class_name, 1)


def quarantine_app_package(app):
    """把与单文件模块冲突的同名包目录移到备份区，保留现场便于排查。"""
    src = os.path.join(APP_DIR, app)
    if not os.path.isdir(src):
        return None
    base = os.path.join(
        os.environ.get("XSPAWNER_DATA_DIR", "/data"), "app-conflicts")
    os.makedirs(base, exist_ok=True)
    root = tempfile.mkdtemp(prefix="{}-package-".format(app), dir=base)
    dst = os.path.join(root, app)
    shutil.move(src, dst)
    return dst

