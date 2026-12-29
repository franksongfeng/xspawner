# XSpawner 指南

**XSpawner** 是一个轻量级的 Python Web 服务集群，用于构建和管理异步 Web 服务。它结合 **Tornado** 的异步处理能力和 **PyWebIO** 的界面组件，简化 Web 应用开发。

------

## 一、核心功能

- **全 Python 技术栈** — 使用纯 Python 开发前端和后端。
- **类即服务（Class as a Service，CaaS）** — 将每个服务定义为独立的类，便于单独组织、复用和管理。
- **简化生命周期管理** — 根据服务依赖关系管理创建、启动和停止。
- **代理支持** — 根级和子级 `Manager` 都能将 HTTP、SSE 和 WebSocket 请求转发到各自子服务树中已登记的服务。根服务可使用配置的证书和私钥终止 TLS。
- **异步编程** — 使用 Tornado 协程进行高性能异步处理。
- **数据库支持** — 通过 Tortoise ORM 将数据存入 SQLite。使用备份脚本将集群数据库和应用文件复制到宿主机。

------

## 二、用途与适用场景

- **内部管理系统**可直接用 XSpawner 快速开发。
- **内容管理系统**可用 XSpawner 作为开发脚手架。

------

## 三、结构

XSpawner 采用容器化部署。每个 Docker 容器运行一个集群，由容器内的 systemd 管理根服务和各级子服务。

- **核心模块**（`administrator.py`、`xspawner.py`、`service.py`、`store.py`、`constants.py`）位于主包根目录。
- **用户应用**位于核心包之外。用户应用可以继承 `Manager`，并包含自己的测试和静态资源。`Config.app` 记录 Web 应用程序名（内置或外部），命令行通过 `--app` 选择 Web 应用程序。
- **示例代码**（`demo/`）覆盖多种使用场景，便于快速上手。
- **部署脚本**（`deploy/*.sh`）负责容器集群的构建、镜像推送与拉取、部署、备份和删除。操作方式见 [容器部署指南](DOCKER.md)。

应用的 `static/` 子目录会通过 `GET /static/<path>` 暴露。例如，`apps/foo/static/logo.png` 对应 `/static/logo.png`。通过根服务的内置代理访问时，路径为 `/proxy/<child-id>/static/<path>`。页面里请使用相对路径（如 `static/logo.png`）。该目录公开可读，不要放密钥等敏感文件。

内置应用程序 `administrator`（`Administrator` 类）只作为根服务使用，管理首页位于 `/admin`。各级子服务使用继承 `Manager` 的用户应用，叶子服务没有下级服务。例如，`job` 登记在 `demo` 下时，可在根服务上使用 `/proxy/job/`，也可通过 `/proxy/demo/proxy/job/` 使用 `demo` 的代理。访问子服务首页时使用末尾斜杠，便于浏览器正确解析相对路径。[HTTP 路由参考](xspawner/docs/PATH.md#manager-子服务代理)

主程序包内部按功能划分了多个子目录和模块。

| 名称             | 类型 | 说明                       |
| :--------------- | :--- | :------------------------- |
| `demo/`          | 目录 | 示例代码目录               |
| `docs/`          | 目录 | 附加信息目录               |
| `static/`        | 目录 | 静态文件目录               |
| `__init__.py`    | 文件 | 包初始化文件               |
| `__main__.py`    | 文件 | `python -m xspawner` 的服务进程入口 |
| `__version__.py` | 文件 | 版本信息文件               |
| `administrator.py` | 文件 | 内置根服务应用程序 `administrator` 的实现类 |
| `constants.py`   | 文件 | 公共常量定义文件           |
| `store.py`       | 文件 | SQL 应用接口和对象关系映射文件 |
| `service.py`     | 文件 | 生成 systemd 单元并管理服务和 socket 的内部模块 |
| `xspawner.py`    | 文件 | Web 请求处理、应用编程接口和应用基类 |

服务状态通过 `Store` 存取。`getValues()` 默认读取未分组的键值。新增记录使用 `addValue()`，更新已有记录使用 `updateValue()`。子服务配置以 UUID 为主键写入 `Children` 分组，通过 `getValues(agg="Children")` 列出。分组、字段和返回值见 [Store 技术文档](xspawner/docs/TD.md#store)。

------

## 四、项目信息

- **许可证**：Apache-2.0
- **作者**：Song Feng
- **联系方式**：43217183@qq.com
- **仓库地址**：https://github.com/franksongfeng/xspawner

------

