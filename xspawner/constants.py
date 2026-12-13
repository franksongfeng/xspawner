#!/usr/bin/python3
# -*- coding: utf-8 -*-
# Copyright © 2025 Song Feng.

import os
import re
from collections import namedtuple

SOFTWARE_ID = "xspawner"
ADMINISTRATOR = "administrator"
APP_PKG = "xspawner_apps"
APP_DIR = os.environ.get("XSPAWNER_APP_DIR") or "apps"
RES_DIR_TEMP = APP_DIR + "/{}/static"
PYTHON_MIME_TYPE = "text/x-python"
ZIP_MIME_TYPE = "application/zip"
CHILDREN_AGG = "Children"
LOOPBACK_HOST = "127.0.0.1"

# 运行数据目录：数据库、日志、备份等可变文件都放这里。
# 容器部署时用 XSPAWNER_DATA_DIR=/data 挂载持久化卷；
# 未设置该变量时退回当前工作目录。
DATA_DIR = os.path.abspath(os.environ.get("XSPAWNER_DATA_DIR", "."))

# 集群标识用于数据库文件名和 systemd 单元名。
CLUSTER = os.environ.get("XSPAWNER_CLUSTER", "default")
if not re.fullmatch(r"[a-z0-9_]+", CLUSTER):
    raise ValueError(f"Invalid XSPAWNER_CLUSTER {CLUSTER!r}: use only a-z, 0-9, and _")
LOCAL_DB = os.path.join(DATA_DIR, f"{CLUSTER}.db")
LOCAL_DB_URL = "sqlite://" + LOCAL_DB
LOG_FILE = os.path.join(DATA_DIR, f"{CLUSTER}.log")

Config = namedtuple("Config", [
    "id", "app", "host", "port", "access", "parent", "log", "severity",
    "ssl", "certfile", "keyfile", "additional",
])


def local_service_config(config: Config) -> Config:
    """Use loopback HTTP for managed children."""
    if config.parent:
        return config._replace(
            host=LOOPBACK_HOST, access=LOOPBACK_HOST, ssl=False, certfile="", keyfile="",
        )
    return config
