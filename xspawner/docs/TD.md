# XSpawner 技术文档

## 术语

- **app（Web 应用程序）**：基于 XSpawner 的内部或外部 Web 应用程序。
  - 内部 app 随核心包提供，例如内置的 `administrator`。
  - 外部 app 位于 `XSPAWNER_APP_DIR` 指定的目录，以独立包加载，使用 `xspawner_apps` 命名空间。
  - 每个 app 提供一个服务类（继承 `Manager`），并可包含路由、测试和静态资源。
  - `app` 指 Web 应用程序本身，而不是它的 Python 包或模块。
- **service（服务）**：app 以某个 `id` 运行起来的实例，拥有独立的监听端口和 systemd 单元。根服务和各级子服务都是服务实例。
- **root service（根服务）**：集群最上层的服务，管理各级子服务。默认应用为内置的 `administrator`（`Administrator` 类），默认实例 ID 为 `admin`。该应用只支持根服务角色，使用 XSpawner 项目版本。
- **child service（子服务）**：根服务以下的服务实例。子服务继承 `Manager`，可以继续管理自己的子服务；末端的叶子服务不登记子服务。
- **cluster（集群）**：一个根服务和它管理的全部子服务，共同运行在同一个容器中。

## 类层次

```mermaid
classDiagram
    class Workerable {
    }

    class Worker {
        loop
        getInstance
        testService
        waitService
        postJson
        postForm
        getInfo
        getAddr
        getLocalAddr
    }

    class Manager {
        isLeaf
        getChildConfig
        getChildConfigs
        getBrothers
        getPort
        postParent
        postChild
        postBrother
        _start_child
        _upgrade_child
        _stop_child
        _test_child
        _deploy_child
        _upload_app
        _download_app
        _clean_app
    }

    class Administrator {
        _
        _start
        _upgrade
        _stop
        _debug
        _trace
    }

    Workerable <|-- Worker

    Worker <|-- Manager

    Manager <|-- Administrator

```

- **Workerable** 定义应用或服务的基础接口。
- **Worker** 实现 Web 请求调度和通用 Store 接口。
- **Manager** 在 `Worker` 基础上提供子服务配置查询、端口查询、应用管理 API、内置代理和集群内服务间调用。
- **Administrator** 继承 `Manager`，实现内置根服务应用 `administrator`，由核心模块 `xspawner.administrator` 提供。[HTTP 路由参考](PATH.md)

`Worker` 和 `Manager` 是基类。服务实例由 `Administrator` 等具体子类创建。

## 系统架构

```mermaid
flowchart TD
    s1["admin（根服务，administrator）"]

    a["a（叶子服务，业务应用）"]
    s2["s2（子服务，用户应用）"]

    d["d（叶子服务，业务应用）"]
    e["e（叶子服务，业务应用）"]

    s1 --> a
    s1 --> s2

    s2 --> d
    s2 --> e
```

- 根服务和各级子服务在同一个容器内运行。每个子服务的应用类继承 `Manager`，可以继续登记并管理下一级服务。
- 箭头表示上级启动和停止下级服务。业务应用通常位于叶节点。
- 同一宿主机可运行多个集群，通过各自的根服务端口访问。

### 子服务代理

每个 `Manager` 通过 `ProxyHandler` 处理 `/proxy/<id>/` 及其子路径。`Manager.getPort(id)` 从当前实例的 `Children` 分组逐层查找登记记录，优先匹配较近的层，未找到时返回 `None`。从 SQLite 查到的端口按进程缓存，登记变更后重新查找。代理使用查到的端口，通过 HTTP 或 WebSocket 连接 `127.0.0.1`。

同一集群的根服务和子服务在同一个容器内使用各自的监听端口。根服务的 `getAddr()` 根据配置的协议、域名或 IP 和端口返回访问地址，例如 `http://192.168.1.10:8000`。子服务通过相同的域名或 IP 和根服务端口访问，例如 `http://192.168.1.10:8000/proxy/demo/`。如果 `demo` 监听 `9001`，代理连接 `127.0.0.1:9001`。

父服务启动或热升级子服务时，通过 `parent_addr` 将根服务的地址写入子服务 systemd 单元的 `XSPAWNER_PARENT_ADDR`。子服务的 `getAddr()` 返回根地址加 `/proxy/<id>`，`POST /get_info` 的 `addr` 字段也使用这个地址。客户端还可以通过 `/proxy/<id1>/proxy/<id2>/` 使用子级 `Manager` 的代理。管理进程间的健康检查使用回环地址。

例如，`/proxy/demo/items?tag=a` 转发为 `/items?tag=a`。请求方法、重定向和状态码见 [Manager 子服务代理路由](PATH.md#manager-子服务代理)。

同一条路由处理普通 HTTP、SSE 和 WebSocket。SSE 在上游连接保持打开时逐块发送。WebSocket 由子服务校验来源并协商子协议，握手成功后在两端转发文本、二进制消息和关闭码。内置 HTTP 转发受所用 Tornado 版本的 HTTP/1.x 解析能力约束，例如 Tornado 6.4 对分块扩展和尾部字段的限制。

### 集群内服务间调用

`Manager` 应用可通过以下异步方法查询或直接调用集群内的关联服务。POST 方法通过目标服务的回环端口发送请求，并返回解析后的响应。

| 方法 | 行为 |
| --- | --- |
| `await self.getBrothers()` | 返回同一父服务下登记的其他服务 ID。根服务返回 `[]`。 |
| `await self.postParent(path, header, body)` | 向直接父服务发送 POST。父服务是启用 TLS 的根服务时使用 HTTPS。根服务调用此方法会抛出 `RuntimeError`。 |
| `await self.postChild(child_id, path, header, body)` | 按 ID 向已登记的直接子服务发送 POST。目标未登记时抛出 `LookupError`。 |
| `await self.postBrother(brother_id, path, header, body)` | 按 ID 向同一父服务下登记的其他服务发送 POST。目标未登记时抛出 `LookupError`。 |

`path` 可带查询参数。`header` 是 HTTP 请求头，`body` 是已经编码的请求体。以下示例向已登记的同级服务 `peer` 发送 JSON。

```python
reply = await self.postBrother(
    "peer",
    "/notify?full=1",
    {"Content-Type": "application/json"},
    b'{"event":"ready"}',
)
```

## Store

每个服务实例在集群共享的 SQLite 数据库中使用独立的状态表 `t_<服务 ID>`。服务启动时先调用 `set_store_table(service_id)` 指定表名，再调用 `open_database(conn, app_module=...)` 初始化数据库并注册应用的 ORM 模型。

| 字段 | 定义 |
| --- | --- |
| `id` | 最长 36 字符的字符串，是整张状态表的主键。 |
| `agg` | 最长 36 字符的可空字符串，用于分组。同一个 `agg` 可对应多条记录。 |
| `value` | 可空的 JSON 值，用于保存服务状态或子服务配置。 |

`xspawner.store.Store` 的以下方法均为异步类方法，调用时使用 `await`。

| 方法 | 行为 |
| --- | --- |
| `getAggs()` | 返回整张表中去重后的 `agg` 列表。存在未分组记录时包含一个 `None`，空表返回 `[]`。 |
| `getValues(agg=None)` | 返回匹配分组的 `{id: value}` 字典。省略 `agg` 或传入 `None` 时，只返回未分组记录。其他值按 `agg` 精确匹配。查询异常时记录错误并返回 `{}`。 |
| `getValue(id)` | 按主键读取 `value`。键不存在或 `value` 为 `None` 时均返回 `None`。 |
| `checkId(id)` | 检查主键是否存在。键存在时返回 `True`，包括 `value` 为 `None` 的记录。空 `id` 或键不存在时返回 `False`。 |
| `addValue(id, value, agg=None)` | 新建记录。成功返回 `True`，主键已存在时返回 `False` 并保留原记录。 |
| `updateValue(id, value)` | 更新已有记录的 `value` 并保留原 `agg`。更新成功返回 `True`，键不存在时返回 `False`。 |
| `delValue(id)` | 按主键直接删除记录。删除成功返回 `True`，键不存在时返回 `False`。 |

`Worker` 通过 `self._store` 引用 `Store` 模型类，并提供同名的异步实例方法。`Manager` 继承这个引用和这些方法。应用可调用 `await self.getValues(agg)` 或 `await self.addValue(id, value, agg=agg)` 指定分组，通过 `await self.getAggs()` 枚举分组，通过 `await self.checkId(id)` 检查主键是否存在。

父服务用 `await self.addValue(str(uuid.uuid4()), child_config, "Children")` 登记子服务，其中 `child_config` 是配置字典，逻辑服务 ID 保存在 `child_config["id"]`。用 `await self.getValues(agg="Children")` 获取 `{UUID 字符串: 配置字典}`。`Manager` 提供子服务配置查询，可用 `await self.getChildConfig(child_id)` 或 `await self.getChildConfigs()`，前者按逻辑服务 ID 查找单条记录，后者返回以逻辑服务 ID 为键的字典。

`await self.isLeaf()` 根据当前服务的直属子服务登记返回布尔值。查询成功时，有有效登记则返回 `False`，否则返回 `True`。数据库查询异常也会产生空结果，此时 `isLeaf()` 同样返回 `True`。

## 启停管理

### 容器内的服务进程入口

根服务的启动脚本和各子服务的 systemd 单元都调用 `python -m xspawner`。下列命令展示容器内根服务的启动形式：

```bash
XSPAWNER_CLUSTER=default /opt/venv/bin/python -u -m xspawner --id admin --app administrator --host 192.168.1.10 --port 8000 --access 0.0.0.0 --log --severity info
```

### 服务管理

每个集群运行在独立容器内。容器内由 systemd 管理服务，实例对应的单元名为 `<cluster>-<id>.service` 和 `<cluster>-<id>.socket`。

`POST /get_children` 返回当前服务登记的子服务逻辑 ID。启动已登记的子服务可调用 `POST /start_child`，请求体为 `{"id": "<child-id>"}`。创建尚未登记的子服务时，向该接口提交包含当前 `Config` 全部字段的请求体。

`POST /stop_child` 仅接受当前服务已登记的直属子服务 ID，其他目标返回 `false`。首次创建子服务时，如果已启动的实例未能通过就绪检查，管理器会尝试停止服务并移除 service 和 socket 单元。`/deploy_child` 预先写入的登记会在清理成功后移除。清理失败时保留已有登记，若此前尚未登记则尝试补登记，供后续清理。已登记子服务重启超时仍保留其单元和登记。

根服务与子服务共用 `Config`。`app` 是 Web 应用程序的名称（见“术语”）。根服务可选择内置的 `administrator`，子服务使用 `XSPAWNER_APP_DIR` 指定的外部应用，加载时使用独立的 `xspawner_apps` 命名空间。旧格式 SQLite 登记不参与恢复，需要用包含 `app` 的配置重新登记。

登记新建子服务时固定设置 `host="127.0.0.1"`、`access="127.0.0.1"`、`ssl=False`、`certfile=""` 和 `keyfile=""`。任意层级的子服务都用根服务地址加上 `/proxy/<id>` 生成对外地址。

| 操作 | 命令 |
| --- | --- |
| 部署 / 更新集群 | `./deploy/cluster.sh <cluster> <host> <root-port>` |
| 在线备份数据库与应用 | `./deploy/backup.sh <cluster>` |
| 删除集群（保留卷） | `./deploy/remove.sh <cluster>` |
| 删除集群并清除卷 | `./deploy/remove.sh <cluster> --purge` |
| 重启集群 | `docker restart xspawner-<cluster>-admin` |
| 查看容器内单元 | `docker exec xspawner-<cluster>-admin systemctl status <cluster>-<id>.service --no-pager` |

完整的容器模型、卷、备份与运维说明见 [容器部署指南](../../DOCKER.md)。

### 容器运行参数

容器从启动环境读取集群和根服务的配置。下表列出 `docker run` 可传入的变量，脚本使用方式见[容器部署指南](../../DOCKER.md)。

| 参数 | 环境变量 |
| --- | --- |
| 集群名称 | `XSPAWNER_CLUSTER`，默认 `default`，匹配 `[a-z0-9_]+` |
| `id` | `XSPAWNER_ID` |
| `app` | `XSPAWNER_APP` |
| 用户应用目录 | `XSPAWNER_APP_DIR` |
| `host` | `XSPAWNER_HOST` |
| `port` | `XSPAWNER_PORT` |
| `access` | `XSPAWNER_ACCESS` |
| `parent` | `XSPAWNER_PARENT` |
| `log` / `severity` | `XSPAWNER_LOG` / `XSPAWNER_SEVERITY` |
| `ssl` / `certfile` / `keyfile` | `XSPAWNER_SSL` / `XSPAWNER_CERTFILE` / `XSPAWNER_KEYFILE` |
| `additional` | `XSPAWNER_ADDITIONAL` |

- `id` 是服务实例标识，`app` 是 Web 应用程序名称。
- `host` 是服务配置的主机名或 IP，`port` 是服务监听端口。根服务使用 `host` 生成对外地址。
- `access` 是服务绑定的监听地址。`0.0.0.0` 监听所有 IPv4 接口，`127.0.0.1` 只监听回环接口。
- `parent` 是父服务的实例 ID，根服务留空。
- 入口脚本根据 `XSPAWNER_LOG` 设置 `--log`，其值保存在 `Config.log` 中。服务始终初始化文件日志，`severity` 指定日志级别。
- 默认入口使用 HTTP。根服务启用 `ssl` 并加载 `certfile` 和 `keyfile` 后，在根端口终止 TLS。客户端用同一域名或 IP 和端口访问根服务及其 `/proxy/<id>/`，证书须覆盖该域名或 IP。[服务访问与 TLS](../../DOCKER.md#6-服务访问与-tls)

| 根服务协议 | Administrator 管理首页示例 | 子服务监听地址示例 |
| --- | --- | --- |
| HTTP | `http://192.168.1.10:8000/admin` | `http://127.0.0.1:9001/` |
| HTTPS | `https://xspawner.com:8000/admin` | `http://127.0.0.1:9001/` |

## 容器部署

镜像通过 [Dockerfile](../../Dockerfile) 构建。容器的[入口脚本](../../docker/entrypoint.sh)生成根服务的 systemd 单元，按 SQLite 登记重建各级子服务的单元，然后让 systemd 作为容器的 PID 1 运行。完整流程见[从源码部署](SRC_DEPLOY.md)和[从 ACR 部署](ACR_DEPLOY.md)。

在宿主机的源码根目录为部署脚本设置执行权限，然后启动默认集群。此示例通过 HTTP 访问 8000 端口。

```bash
chmod +x deploy/*.sh
./deploy/cluster.sh default 192.168.1.10 8000
```

验证容器内的 systemd 和根服务，再检查 HTTP 健康端点。将示例 IP 换成部署机器的地址。

```bash
docker exec xspawner-default-admin ps -p 1 -o comm=
docker exec xspawner-default-admin systemctl is-active default-admin.service default-admin.socket
curl -fsS http://192.168.1.10:8000/ping
```

通过界面启动子服务后，可以按实际实例 ID 查看单元状态。SQLite 数据库位于持久化卷中的 `/data/default.db`。在线备份请用脚本同时导出数据库和应用。

```bash
docker exec xspawner-default-admin systemctl is-active default-hello.service default-hello.socket
./deploy/backup.sh default
```

远程运维可以通过 SSH 登录部署宿主机并执行仓库脚本，也可以使用 Docker Context 查看远程容器状态。

```bash
docker context create xspawner-prod --docker 'host=ssh://ops@192.168.1.10'
docker --context xspawner-prod ps --filter label=xspawner.managed=true
docker --context xspawner-prod logs xspawner-default-admin
```

## 未来

- 完善服务的身份认证和权限控制。

## 状态输出样例

[systemd 历史状态记录](service_status.txt) 展示 `systemctl show` 的字段和格式。当前容器部署的单元名为 `<cluster>-<id>.service` 和 `<cluster>-<id>.socket`。
