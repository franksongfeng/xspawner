#!/usr/bin/python3
# -*- coding: utf-8 -*-
# Copyright © 2025 Song Feng.

##############################################################################
# Libraries
##############################################################################

import inspect
import json
import re
import os
import datetime
import subprocess
from typing import Optional, Tuple
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from tornado.ioloop import IOLoop
from tortoise.transactions import in_transaction
from tortoise import Tortoise, fields, models

from xspawner.constants import Config
from xspawner.log import Log
from xspawner.validation import is_valid_service_id


##############################################################################
# Constants and Variables and Functions
##############################################################################

_logger = Log(__name__)


def set_store_logger(logger: Log) -> None:
    global _logger
    _logger = logger


def caller_module(idx=1):
    # stack[0]    caller_module() 自己
    # stack[1]    init_database()（它调用了 caller_module()）
    # stack[2]    调用 init_database() 的那个函数（最终用户代码）
    caller_frame = inspect.stack()[idx]
    return inspect.getmodule(caller_frame[0])


def make_connection_str(setting: dict) -> str:
    if "category" not in setting:
        raise ValueError(f"Miss category parameter in setting {setting}")
    category = setting["category"]

    if category != "sqlite":
        raise ValueError(f"Invalid category: {category}")
    return f"sqlite://{setting['file']}"


def _parse_sqlite_url(conn_str: str) -> Tuple[str, str]:
    if not isinstance(conn_str, str):
        raise ValueError("Expected a SQLite connection string")

    scheme, separator, _ = conn_str.partition("://")
    if not separator or scheme.lower() != "sqlite":
        raise ValueError("Unsupported database scheme. Expected sqlite://")

    url = urlsplit(conn_str)
    path = url.netloc + url.path
    if not path:
        raise ValueError("Empty SQLite database path")

    # 兼容 sqlite:////abs/path 形式。
    if path.startswith("//"):
        path = path[1:]
    return path, url.query


def parse_connection_str(conn_str: str) -> dict:
    """解析 SQLite 连接字符串并返回数据库文件路径。"""
    path, _ = _parse_sqlite_url(conn_str)
    return {"category": "sqlite", "file": path}


async def open_database(conn: str, plugin_module: Optional[str] = None):
    """初始化连接，并为存储模块及可选的插件模块注册模型和建表。"""
    path, query = _parse_sqlite_url(conn)
    db_url = make_connection_str({"category": "sqlite", "file": path})
    if query:
        db_url += "?" + query

    options = {}
    if "_enable_global_fallback" in inspect.signature(Tortoise.init).parameters:
        # 每个服务进程有一个数据库，初始化和后续查询分别在不同任务中运行。
        options["_enable_global_fallback"] = True
    await Tortoise.init(
        db_url=db_url,
        modules={
            'models': [__name__, plugin_module] if plugin_module else [__name__]
        },
        **options,
    )

    await Tortoise.generate_schemas(safe=True)

    connection = get_database_connection()
    await connection.execute_query("PRAGMA journal_mode=WAL;")
    await connection.execute_query("PRAGMA busy_timeout=5000;")


def get_database_connection():
    return Tortoise.get_connection("default")

def get_database_category() -> str:
    conn_obj = get_database_connection()
    return conn_obj.capabilities.dialect


async def close_database():
    '''
    关闭所有数据库连接
    '''
    await Tortoise.close_connections()


def _quote_identifier(name: str) -> str:
    """SQL 标识符转义：双引号包裹，内部双引号翻倍"""
    return '"' + name.replace('"', '""') + '"'


# ============================================================================
# 直接 SQL 执行支持
# ============================================================================

_TABLE_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _check_ident(name: str) -> str:
    """表名/列名白名单校验，避免拼接 SQL 时的注入风险。"""
    if not isinstance(name, str) or not _TABLE_NAME_RE.match(name):
        raise ValueError(f"Invalid identifier: {name!r}")
    return name


async def execute_sql(sql: str, params: Optional[list] = None,
                      adapt: bool = True) -> int:
    """
    执行一条写操作 SQL（INSERT / UPDATE / DELETE / DDL）。

    参数:
      - sql:    SQL 语句，占位符用 '?'
      - params: 占位符对应的参数列表
      - adapt:  为兼容旧调用保留。直接使用 SQLite 占位符

    返回:
      受影响的行数。驱动不提供时返回 -1。
    """
    conn = get_database_connection()
    try:
        return await conn.execute_query(sql, params or [])
    except Exception as e:
        raise RuntimeError(f"execute_sql failed: {e}\nSQL: {sql}\nPARAMS: {params}") from e


async def select_sql(sql: str, params: Optional[list] = None,
                     adapt: bool = True) -> list:
    """
    执行 SELECT，返回 list[dict]。每行是 {列名: 值} 的字典。
    """
    conn = get_database_connection()
    try:
        return await conn.execute_query_dict(sql, params or [])
    except Exception as e:
        raise RuntimeError(f"select_sql failed: {e}\nSQL: {sql}\nPARAMS: {params}") from e


async def select_one(sql: str, params: Optional[list] = None,
                     adapt: bool = True) -> Optional[dict]:
    """返回第一行 dict，无结果返回 None。"""
    rows = await select_sql(sql, params, adapt=adapt)
    return rows[0] if rows else None


async def select_value(sql: str, params: Optional[list] = None,
                       adapt: bool = True):
    """返回第一行第一列的值，无结果返回 None。"""
    row = await select_one(sql, params, adapt=adapt)
    if not row:
        return None
    return next(iter(row.values()))


async def execute_many(sql: str, params_list: list,
                       adapt: bool = True) -> int:
    """
    批量执行同一条 SQL，参数列表逐条传入。
    返回成功执行的条数。
    """
    conn = get_database_connection()
    ok = 0
    for params in params_list:
        try:
            await conn.execute_query(sql, params or [])
            ok += 1
        except Exception as e:
            raise RuntimeError(
                f"execute_many failed at {ok + 1}/{len(params_list)}: {e}\n"
                f"SQL: {sql}\nPARAMS: {params}"
            ) from e
    return ok


async def execute_script(script: str) -> bool:
    """执行 SQLite 多语句脚本。"""
    await get_database_connection().execute_script(script)
    return True


async def execute_sql_file(fpath: str) -> bool:
    """从文件加载并执行 SQL 脚本。"""
    if not os.path.isfile(fpath):
        raise FileNotFoundError(f"SQL file not found: {fpath}")
    with open(fpath, "r", encoding="utf-8") as f:
        script = f.read()
    return await execute_script(script)


# ---------------- 事务 ----------------
@asynccontextmanager
async def transaction(connection_name: str = "default"):
    """
    事务上下文：

        async with transaction() as tx:
            await tx.execute_query("INSERT ...", [...])
            await tx.execute_query("UPDATE ...", [...])
        # 正常退出自动 commit，异常自动 rollback
    """
    async with in_transaction(connection_name) as tx:
        yield tx


# ---------------- 元数据 ----------------
async def list_tables() -> list:
    """返回当前数据库中的所有表名。"""
    rows = await select_sql(
        "SELECT name FROM sqlite_master "
        "WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    )
    return [next(iter(r.values())) for r in rows]


async def table_exists(name: str) -> bool:
    """判断表是否存在。"""
    _check_ident(name)
    tables = await list_tables()
    return name in tables


async def get_service_values(service_id: str, agg: str) -> dict:
    """Read a service's state table without switching the process's Store model."""
    if not is_valid_service_id(service_id):
        return {}
    table = _quote_identifier(f"t_{service_id}")
    rows = await select_sql(f"SELECT id, value FROM {table} WHERE agg = ?", [agg])
    records = {}
    for row in rows:
        value = row["value"]
        if isinstance(value, (str, bytes)):
            try:
                value = json.loads(value)
            except ValueError:
                continue
        records[row["id"]] = value
    return records


async def get_sqlite_change_counters() -> Optional[Tuple[object, int, int]]:
    """Track SQLite changes from both the current connection and other connections."""
    connection = get_database_connection()
    row = await select_one(
        "SELECT data_version, total_changes() AS local_changes FROM pragma_data_version"
    )
    return (connection, row["data_version"], row["local_changes"]) if row else None


async def describe_table(name: str) -> list:
    """返回 SQLite 表的列信息。"""
    _check_ident(name)
    return await select_sql(f"PRAGMA table_info('{name}')")


# ============================================================================
# 销毁数据库
# ============================================================================

def _drop_sqlite_database(file):
    files_to_delete = [file, f"{file}-shm", f"{file}-wal"]
    for fname in files_to_delete:
        if os.path.exists(fname):
            os.remove(fname)


async def drop_database(conn: str):
    setting = parse_connection_str(conn)
    await IOLoop.current().run_in_executor(None, backup_database, conn)
    try:
        await close_database()
    except Exception:
        pass
    _drop_sqlite_database(setting["file"])


async def checkpoint_database():
    await get_database_connection().execute_query("PRAGMA wal_checkpoint(TRUNCATE);")


# ============================================================================
# 备份数据库
# ============================================================================

def _backup_sqlite_database(file: str, outfile: str = None) -> bool:
    """
    用 sqlite3 CLI 的 .backup 命令备份 SQLite 数据库。

    - .backup 使用 SQLite 的在线备份 API，自动合并 WAL 中的未合并数据
    - 备份期间不阻塞其他连接
    - 目标文件不存在则创建，存在则覆盖

    参数:
      - file:    源数据库路径
      - outfile: 输出文件，默认 f"{file}.bak"

    返回:
      - True  备份成功
      - False 源文件不存在（没什么可备份）
      - 异常  sqlite3 执行失败
    """
    if not os.path.exists(file):
        return False

    if outfile is None:
        outfile = f"{file}.{_timestamp()}"

    # 通过 stdin 传 .backup，避免命令行的引号/空格解析问题
    result = subprocess.run(
        ["sqlite3", file],
        input=f".backup '{outfile}'\n".encode(),
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"sqlite3 backup failed: {result.stderr.decode(errors='replace')}"
        )

    return True


def backup_database(conn: str, outfile: str = None) -> bool:
    setting = parse_connection_str(conn)
    return _backup_sqlite_database(setting["file"], outfile)


# ============================================================================
# 模型定义
# ============================================================================

# 有键模型
# id: 自定义字符串或UUID/GUID标准字符串
class IdentifiedModel(models.ModelMeta):
    def __new__(cls, name, bases, attrs):
        if "id" not in attrs:
            attrs['id'] = fields.CharField(max_length=36, pk=True)
        if '__str__' not in attrs:
            def auto_str(self):
                return f"{name}({self.id})"
            attrs['__str__'] = auto_str
        return super().__new__(cls, name, bases, attrs)


# 层次模型
class TieredModel(IdentifiedModel):
    def __new__(cls, name, bases, attrs):

        meta_class = attrs.get("Meta")
        fk_mapping = getattr(meta_class, "fk_mapping", {}) if meta_class else {}

        # acquire app lablel
        app_label = getattr(meta_class, "app", "models") if meta_class else "models"

        # reference parent
        if "parent" not in attrs and "parent" not in fk_mapping:
            attrs['parent'] = fields.ForeignKeyField(
                f"{app_label}.{name}",  # like "models.XXXModel"
                null=True,
                on_delete=fields.SET_NULL,
                related_name="+",               # No reverse access
            )

        # handle fields in fk_mapping
        for field_name, related_model in fk_mapping.items():
            if field_name not in attrs:
                attrs[field_name] = fields.ForeignKeyField(
                    related_model,
                    null=True,
                    on_delete=fields.SET_NULL,
                )

        return super().__new__(cls, name, bases, attrs)


# 状态模型
# 一行一个键：id 就是键（主键由 IdentifiedModel 提供）。
# 表名在服务启动时由 set_store_table() 设为 t_<服务标识>，
# 因此每个服务实例在共用的 <cluster>.db 里都有自己的一张状态表。
# 子服务配置使用 Children 分组和 UUID 主键，逻辑服务 ID 保存在 value.id。
# 普通状态的主键和分组由使用该表的服务指定。
class Store(models.Model, metaclass=IdentifiedModel):
    agg = fields.CharField(max_length=36, null=True)
    value = fields.JSONField(null=True)                 # 状态值

    class Meta:
        # 服务启动时由 set_store_table() 改为 t_<服务标识>。
        table = "t_store"

    @classmethod
    async def getAggs(cls) -> list:
        """返回去重后的 agg 列表，包含已有记录中的 None。"""
        return await cls.all().distinct().values_list("agg", flat=True)

    @classmethod
    async def getValues(cls, agg=None) -> dict:
        """按 agg 返回键值，默认只返回 agg 为 None 的记录。"""
        _logger.info(f"getValues BEG table={cls._meta.db_table}")
        try:
            models = await cls.filter(agg=agg)
            rt = {m.id: m.value for m in models}
            _logger.info(f"getValues END {len(rt)}")
            return rt
        except Exception as e:
            _logger.error(f"getValues EXP: {e}")
            return {}

    @classmethod
    async def getValue(cls, id: str):
        """取一个键的值。"""
        _logger.info(f"getValue BEG id={id}")
        if not id:
            _logger.warning("getValue: empty id")
            return None
        try:
            model = await cls.get_or_none(id=id)
            if model is None:
                _logger.info(f"getValue END {id} no-hit")
                return None
            _logger.info(f"getValue END {id} type={type(model.value).__name__}")
            return model.value
        except Exception as e:
            _logger.error(f"getValue EXP {id}: {e}")
            return None

    @classmethod
    async def checkId(cls, id: str) -> bool:
        """判断指定的状态键是否存在。"""
        if not id:
            return False
        return await cls.filter(id=id).exists()

    @classmethod
    async def addValue(cls, id: str, value, agg=None) -> bool:
        """新增一个键值；键已存在时不覆盖并返回 False。"""
        _logger.info(f"addValue BEG id={id} type={type(value).__name__}")
        if not id:
            _logger.warning("addValue: empty id")
            return False
        try:
            await cls.create(
                id=id,
                value=value,
                agg=agg,
            )
            _logger.info(f"addValue END {id} created")
            return True
        except Exception as e:
            _logger.error(f"addValue EXP {id}: {e}")
            return False

    @classmethod
    async def updateValue(cls, id: str, value) -> bool:
        """更新已有键的值，键不存在时返回 False。"""
        _logger.info(f"updateValue BEG id={id} type={type(value).__name__}")
        if not id:
            _logger.warning("updateValue: empty id")
            return False
        try:
            updated = await cls.filter(id=id).update(value=value)
            if not updated:
                _logger.info(f"updateValue END {id} no-hit")
                return False
            _logger.info(f"updateValue END {id} updated")
            return True
        except Exception as e:
            _logger.error(f"updateValue EXP {id}: {e}")
            return False

    @classmethod
    async def delValue(cls, id: str) -> bool:
        """删除一个键值。"""
        _logger.info(f"delValue BEG id={id}")
        if not id:
            _logger.warning("delValue: empty id")
            return False
        try:
            deleted = await cls.filter(id=id).delete()
            if not deleted:
                _logger.info(f"delValue END {id} no-hit")
                return False
            _logger.info(f"delValue END {id} deleted")
            return True
        except Exception as e:
            _logger.error(f"delValue EXP {id}: {e}")
            return False


def set_store_table(service_id: str) -> str:
    """把状态模型的表名设为 t_<service_id>（插件实例的名字）。

    每个服务进程启动时调用一次，必须在 Tortoise.init/generate_schemas 之前，
    这样同一个 <cluster>.db 里每个服务实例各有自己的一张状态表。
    """
    if not service_id:
        raise ValueError("service_id must not be empty")
    table = f"t_{service_id}"
    Store._meta.db_table = table
    return table


_CONFIG_DEFAULTS = {
    "plugin": "",
    "host": "",
    "port": 0,
    "access": "",
    "parent": "",
    "log": False,
    "severity": "info",
    "ssl": False,
    "certfile": "",
    "keyfile": "",
    "additional": "",
}

_CONFIG_FIELDS = tuple(Config._fields)


def is_config_data(value) -> bool:
    """判断 value 是否为服务配置数据（按字段形状识别，不依赖保留键）。"""
    return isinstance(value, dict) and all(name in value for name in _CONFIG_FIELDS)


def config_to_dict(config: Config) -> dict:
    """把服务配置元组转成可写入 JSON 数据。"""
    if not isinstance(config, Config):
        raise TypeError(f"Expected Config instance, got {type(config)}")
    data = config._asdict()
    for name, default in _CONFIG_DEFAULTS.items():
        if data.get(name) is None:
            data[name] = default
    if not data.get("id"):
        raise ValueError("Config.id must not be empty")
    return data


def value_to_config(value) -> Config:
    """把服务配置值还原成 Config 元组。"""
    if not is_config_data(value):
        raise TypeError(f"Expected config data, got {type(value)}")
    kwargs = {}
    for name in Config._fields:
        v = value.get(name)
        if v is None:
            v = _CONFIG_DEFAULTS.get(name, "")
        kwargs[name] = v
    return Config(**kwargs)

def _timestamp() -> str:
    return datetime.datetime.now().strftime("%Y%m%d%H%M%S")
