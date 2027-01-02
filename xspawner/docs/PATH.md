# HTTP 路由参考

下表按实现类列出内置 API 和页面。`administrator` 是默认根服务应用，实例 ID 默认为 `admin`，由 `Administrator` 类实现。用户应用可以注册额外的 API 和页面，服务启动时挂载应用路由。[类层次](TD.md#类层次)

默认根服务的管理首页为 `<scheme>://<host>:<port>/admin`。默认使用 `http`。启用 TLS 并加载证书和私钥后，由根服务终止 TLS，客户端使用 `https` 访问根服务和子服务代理。调用子服务的路由时，将路径接在根服务地址的 `/proxy/<id>` 后。[服务访问与 TLS](../../DOCKER.md#6-服务访问与-tls)

## Worker

| 路径 | HTTP 方法 | 用途 |
| --- | --- | --- |
| `/` | GET | 默认显示 XSpawner 项目简介。应用可注册自定义首页。 |
| `/ping` | GET | 检查服务是否响应，返回 `pong`。 |
| `/static/<path>` | GET、HEAD | 读取当前用户应用 `static/` 目录中的文件。 |
| `/get_config` | GET、POST、OPTIONS | 返回当前实例的 `Config`。POST 请求体可传 `{}`。 |
| `/get_info` | GET、POST、OPTIONS | 返回配置、对外地址 `addr`、进程号 `pid`、版本和启动时间等信息。POST 请求体可传 `{}`。 |

内置 `Administrator` 的管理首页和 `/get_info` 的 `vsn` 显示 XSpawner 项目版本。其他服务显示各自应用的版本，应用未声明版本时返回 `undefined`。

## Manager 子服务代理

所有 `Manager` 子类都提供内置代理，包括根服务和子级服务。每个 `Manager` 的 `/proxy/<id>/` 在自己的子服务树内查找已登记的目标，`id` 是目标服务的逻辑 ID。默认根服务使用 `Administrator`，它的代理覆盖整个集群的子服务。

| 路径 | HTTP 方法 | 用途 |
| --- | --- | --- |
| `/proxy/<id>`、`/proxy/<id>/<path>` | GET、POST、PUT、DELETE、PATCH、HEAD、OPTIONS | 按 ID 查找并转发到服务树中的子服务。GET 支持 WebSocket 升级。也可转发 SSE。 |

代理去掉 `/proxy/<id>` 前缀，并保留后续路径和查询参数。访问子服务首页的普通 GET 或 HEAD 请求会重定向到带末尾斜杠的路径。未登记的子服务返回 `404`，无法连接子服务时返回 `502`。[子服务代理实现](TD.md#子服务代理)

例如，根服务上的 `GET /proxy/demo/ping` 请求 `demo` 的 `/ping`。如果 `demo` 是 `Manager` 且登记了子服务 `job`，可以从根服务直接请求 `GET /proxy/job/ping`，也可以通过 `GET /proxy/demo/proxy/job/ping` 使用 `demo` 的代理。

## Manager

以下 API 由 `Manager` 实现，`Administrator` 通过继承提供同样的 API。

| 路径 | HTTP 方法 | 请求参数和用途 |
| --- | --- | --- |
| `/get_children` | GET、POST、OPTIONS | 无业务参数。返回当前实例登记的子服务 ID 列表。 |
| `/start_child` | GET、POST、OPTIONS | 用 `id` 启动已登记的直属子服务。首次创建时用 POST 提交完整的 `Config` JSON。 |
| `/upgrade_child` | GET、POST、OPTIONS | 用 `id` 重启已登记的直属子服务，等待更新后的应用就绪。 |
| `/stop_child` | GET、POST、OPTIONS | 用 `id` 停止已登记的直属子服务，并尝试移除其登记。目标不在当前服务的直属登记中时返回 `false`。 |
| `/test_child` | GET、POST、OPTIONS | 用 `id`、`app` 和 `port` 运行应用的测试。 |
| `/deploy_child` | POST、OPTIONS | 用 `multipart/form-data` 上传应用文件，并提交 `id` 和 `port`。安装 PEP 723 依赖、校验入口类后创建并启动子服务。 |
| `/upload_app` | POST、OPTIONS | 用 `multipart/form-data` 上传 `.py` 或 `.zip`，将文件安装到应用目录。 |
| `/download_app` | GET、POST、OPTIONS | 用 `app` 下载应用。包目录以 ZIP 附件返回，单文件应用以 Python 文件返回。 |
| `/clean_app` | GET、POST、OPTIONS | 用 `app` 清理应用文件和已加载模块。 |

普通 API 的 GET 参数来自查询字符串，POST 参数来自 JSON 请求体。启动、升级、停止和清理操作宜使用 POST。上传时使用 `file` 作为文件表单字段。两个上传路由的业务请求需要 multipart POST。`OPTIONS` 是预检请求，返回 `204`，不会执行操作。

`/start_child` 和 `/deploy_child` 首次创建子服务时，若就绪检查超时，会返回 `false` 并尝试清理已启动的 systemd 单元。[启动失败后的登记处理](TD.md#服务管理)

启动或升级时上传单个模块 `abc.py`，会安装为 `abc/` 应用包。包内的 `abc.py` 保留原始源码，生成的 `__init__.py` 暴露应用入口。`__init__.py` 是包入口保留文件名。

替换已有应用时先备份旧版本。安装或入口校验失败时会尝试恢复，恢复失败的备份会留在应用目录下。该回滚发生在应用安装阶段，管理页随后才重启服务。

`app` 是 Web 应用程序（web application）的名称，定义见[术语](TD.md#术语)。创建子服务时，完整 `Config` JSON 使用 `app` 指定用户应用。

## Administrator

以下路由是根 `Administrator` 的 PyWebIO 页面。浏览器用 GET 加载页面，再在同一路径发起 WebSocket 升级，表单提交和页面交互通过 WebSocket 会话处理。

| 路径 | HTTP 方法 | 用途 |
| --- | --- | --- |
| `/admin` | GET | 管理首页，列出根服务及其直接登记的子服务。 |
| `/start` | GET | 打开启动服务页面，可上传应用并创建子服务。 |
| `/upgrade` | GET | 打开更新服务页面。上传应用后，先安装 PEP 723 依赖并校验应用入口类的类名，再热升级已登记的子服务。 |
| `/stop` | GET | 打开停止服务页面。 |
| `/trace` | GET | 打开日志页面。 |
| `/debug` | GET | 打开 Python 调试页面。 |

服务管理页面和 API 应只对可信设备开放。部署与访问范围见 [Docker 部署说明](../../DOCKER.md#10-安全与限制)。
