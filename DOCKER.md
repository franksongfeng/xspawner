# Docker 容器化部署

## 1. 架构

容器边界是 **根服务集群**（默认根服务应用程序为 `administrator`）：

```
宿主机
├── xspawner-default-admin             default 集群
│   └── 根服务 + （多级）子服务
└── ...
```

- **一个集群 = 一个容器**。根服务和它管理的所有子服务都在同一个容器内，由容器里的 systemd 管理。每个服务有独立的 service 和 socket 单元。
- **服务树**：根服务下辖多级子服务。子服务的类继承 `Manager`，可以继续管理自己的子服务；叶子服务不登记子服务。
- **默认根服务应用程序**是内置的 `administrator`（`Administrator` 类，只支持根服务角色），默认实例 ID 为 `admin`。它在同一端口提供管理首页 `/admin` 和子服务代理 `/proxy/<id>/`，启用 TLS 并加载证书和私钥后，由根服务终止 TLS。[HTTP 路由参考](xspawner/docs/PATH.md)
- **同一镜像可供多个集群使用**。域名或 IP、集群名、根服务实例 ID 和端口在 `docker run` 时通过环境变量传入。
- 全部用 `docker build` / `docker run` 完成，不使用 Docker Compose。
- 基础系统默认是 **Ubuntu 20.04 / Python 3.8**，也可构建 **Ubuntu 24.04 / Python 3.12** 镜像。
- 集群之间通过独立的容器名、数据卷和应用卷隔离。

镜像包含所选的 Ubuntu、对应的系统 Python、systemd、sqlite3 和 curl。

## 2. 部署文件

| 文件 | 作用 |
|---|---|
| `Dockerfile` | 所有集群共用的通用镜像 |
| `docker/install-deps.py` | 从 `pyproject.toml` 安装运行时 Python 依赖 |
| `docker/entrypoint.sh` | 生成根服务的 systemd unit，设置集群级环境，最后 `exec systemd` |
| **`deploy/build.sh`** | 本地构建默认使用 `xspawner:latest`；指定仓库时按项目版本构建并推送 |
| **`deploy/push.sh`** | 把本地镜像推送到指定镜像仓库（多标签、`--all-tags`、自动登录） |
| **`deploy/pull.sh`** | 从镜像仓库拉取镜像，默认重命名为 `xspawner:latest`，支持按摘要拉取 |
| `deploy/lib-image.sh` | `push.sh` / `pull.sh` 共用的镜像引用解析、校验和 `docker login` 函数 |
| **`deploy/cluster.sh`** | 部署一个集群：准备卷和运行参数，启动容器 |
| `deploy/backup.sh` | 在线备份集群 SQLite 数据库和应用目录，并复制到宿主机 |
| `deploy/remove.sh` | 删除集群容器；`--purge` 同时删除数据卷、应用卷及可选的证书卷 |

从宿主机使用 `deploy/*.sh` 和 `docker` 命令管理集群。容器内由 systemd 通过 `python -m xspawner` 启动服务进程，`xspawner/service.py` 提供生成单元和管理服务的内部函数。

## 3. 快速开始（单集群）

前置条件为 Docker Engine 20.10+。各集群共享宿主机网络，根服务和子服务的监听端口须避免冲突。

```bash
chmod +x deploy/*.sh

# 1) 构建一次通用镜像
./deploy/build.sh

# 2) 在 192.168.1.10 上部署 default 集群
./deploy/cluster.sh default 192.168.1.10 8000
```

> 如果镜像已经发布到镜像仓库，可以跳过构建，用 `./deploy/pull.sh <registry>/<namespace>/xspawner:<tag>` 拉到本机再部署，见第 4 节。

完整部署示例见[从源码部署](xspawner/docs/SRC_DEPLOY.md)和[从 ACR 部署](xspawner/docs/ACR_DEPLOY.md)。

访问：

```
http://192.168.1.10:8000/admin
```

xspawner 容器的构建与启动参数如下。

```bash
./deploy/build.sh

docker run -d --name xspawner-default-admin \
    --label xspawner.managed=true \
    --label xspawner.cluster=default \
    --label xspawner.role=root \
    --network host --privileged --cgroupns=host \
    --stop-signal SIGRTMIN+3 --stop-timeout 30 --restart unless-stopped \
    --tmpfs /run --tmpfs /run/lock --tmpfs /tmp \
    -e XSPAWNER_CLUSTER=default \
    -e XSPAWNER_ID=admin \
    -e XSPAWNER_APP=administrator \
    -e XSPAWNER_HOST=192.168.1.10 \
    -e XSPAWNER_PORT=8000 \
    -e XSPAWNER_ACCESS=0.0.0.0 \
    -e XSPAWNER_LOG=true \
    -e XSPAWNER_SEVERITY=info \
    -e XSPAWNER_DATA_DIR=/data \
    -v xspawner-default-apps:/opt/xspawner/user-apps \
    -v xspawner-default-data:/data \
    xspawner:latest
```

### 选择 Ubuntu 版本

`UBUNTU_VERSION` 选择容器的基础系统，支持 `20.04` 和 `24.04`。两个版本都使用 `xspawner:latest` 作为默认标签。要构建并启动 Ubuntu 24.04 镜像，先运行构建脚本，再部署：

```bash
UBUNTU_VERSION=24.04 ./deploy/build.sh
./deploy/cluster.sh default 192.168.1.10 8000
```

需要在本机同时保留两个版本时，构建和部署同一版本时使用相同的自定义标签：

```bash
UBUNTU_VERSION=20.04 XSPAWNER_IMAGE=xspawner:ubuntu20.04 ./deploy/build.sh
UBUNTU_VERSION=24.04 XSPAWNER_IMAGE=xspawner:ubuntu24.04 ./deploy/build.sh
```

### 国内网络 / Docker Hub 不可达

如果 Docker 在拉取 `ubuntu:20.04` 或 `ubuntu:24.04` 时报告连接超时，可在宿主机的 `/etc/docker/daemon.json` 中配置 `registry-mirrors`。保留已有的 JSON 配置，并使用加速器服务为你的账号提供的地址。

```json
{
  "registry-mirrors": ["https://<你的加速器ID>.mirror.aliyuncs.com"]
}
```

保存配置后，重启 Docker 并拉取基础镜像。

```bash
sudo systemctl restart docker
docker pull ubuntu:20.04
# 构建 24.04 镜像时使用
# docker pull ubuntu:24.04
```

基础镜像拉取成功后，接下来构建 `xspawner:latest`。

```bash
cd /opt/xspawner

APT_MIRROR=http://mirrors.aliyun.com/ubuntu \
PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/ \
./deploy/build.sh
```

> `build.sh` 会先检查所选 Ubuntu 基础镜像是否已在本地。`APT_MIRROR` 同时适用于 20.04 的 `sources.list` 和 24.04 的 `ubuntu.sources`。
>
> 构建过程中如果出现 `legacy builder is deprecated`，可以忽略。

确认镜像：

```bash
docker images | grep xspawner
```

应看到：

```bash
xspawner    latest    ...
```

## 4. 镜像仓库：推送与拉取

镜像在开发机构建一次，通过镜像仓库分发到各台部署机，部署机就不必安装构建依赖。`deploy/push.sh` 和 `deploy/pull.sh` 只负责打标签、登录和传输，不改变“所有集群共用一个镜像”的模型。

### 4.1 约定

- 镜像引用统一写作 `<registry>/<namespace>/<repo>:<tag>`，也可以用摘要固定版本：`...@sha256:<64位十六进制>`。
- 本地镜像名由 `XSPAWNER_IMAGE` 指定，默认 `xspawner:latest`；`cluster.sh` 按这个名字启动容器。
- 仓库地址必须**全小写**且**带命名空间**。只写 `xspawner` 会被 Docker 展开成 `docker.io/library/xspawner`，脚本会直接拒绝，避免误推/误拉官方镜像。
- 凭据只从环境变量或文件读取，不写进命令行参数，避免落进 shell 历史。
- 不写 registry 时按 Docker Hub（`docker.io`）处理。

### 4.2 推送到镜像仓库

日常发布只需指定仓库。`build.sh` 读取 `xspawner/__version__.py`，为本地镜像和远端镜像使用相同的版本标签。

```bash
bash deploy/build.sh registry.example.com/my-ns/xspawner
```

需要指定其他标签时，将标签作为第二个参数。例如，下列命令构建本地 `xspawner:rc1` 并推送远端 `:rc1`。

```bash
bash deploy/build.sh registry.example.com/my-ns/xspawner rc1
```

已经构建好镜像时，可单独推送。

```bash
./deploy/build.sh

# 显式给仓库和标签
./deploy/push.sh registry.example.com/my-ns/xspawner 1.2.3 latest

# 或者只为这次调用设置仓库，位置参数只当标签
XSPAWNER_REPO=registry.example.com/my-ns/xspawner ./deploy/push.sh 1.2.3
```

推送前需要登录。交互式登录最省事，密码不会进 shell 历史：

```bash
docker login registry.example.com
```

CI 里可以交给脚本自动登录：

```bash
XSPAWNER_REGISTRY_USER=my-name \
XSPAWNER_REGISTRY_PASSWORD="$ACR_TOKEN" \
./deploy/push.sh registry.example.com/my-ns/xspawner 1.2.3
```

密码不想放进环境变量时改用文件（脚本会去掉文件末尾的换行和 CR）：

```bash
XSPAWNER_REGISTRY_USER=my-name \
XSPAWNER_REGISTRY_PASSWORD_FILE=/run/secrets/acr-password \
./deploy/push.sh registry.example.com/my-ns/xspawner 1.2.3
```

也可以通过环境变量配置发布：

```bash
XSPAWNER_PUSH=true \
XSPAWNER_REPO=registry.example.com/my-ns/xspawner \
XSPAWNER_TAG=1.2.3 \
./deploy/build.sh
```

推送本机在指定仓库名下已有的全部标签：

```bash
./deploy/push.sh registry.example.com/my-ns/xspawner --all-tags
```

推送成功后会打印每个标签的 `digest` 和对应的拉取命令。本地 `xspawner:latest` 不会被改名，只是额外打上了仓库标签。

### 4.3 从镜像仓库拉取

```bash
# 拉取并同时打上 xspawner:latest（默认行为）
./deploy/pull.sh registry.example.com/my-ns/xspawner:1.2.3

# 只拉取，不改本地标签
./deploy/pull.sh registry.example.com/my-ns/xspawner:1.2.3 --no-retag

# 按摘要拉取，先将 IMAGE_DIGEST_HEX 设为 sha256: 后的 64 位十六进制值
./deploy/pull.sh "registry.example.com/my-ns/xspawner@sha256:${IMAGE_DIGEST_HEX}"

# 存成另一个本地名
XSPAWNER_IMAGE=xspawner:1.2.3 ./deploy/pull.sh registry.example.com/my-ns/xspawner:1.2.3
```

按摘要拉取时，`pull.sh` 会在 Docker 输出摘要的情况下比较它与请求的摘要。镜像 ID 由本地镜像检查结果提供。默认给拉取的镜像加上本地标签 `xspawner:latest`，之后可直接运行 `./deploy/cluster.sh ...`。

也可以把“拉取”交给 `cluster.sh`，部署机不用手工执行 `pull.sh`：

```bash
# 本地没有该镜像时从仓库拉取
XSPAWNER_IMAGE=registry.example.com/my-ns/xspawner:1.2.3 \
XSPAWNER_PULL=true \
./deploy/cluster.sh default 192.168.1.10 8000

# 每次重建集群前拉取仓库镜像
XSPAWNER_IMAGE=registry.example.com/my-ns/xspawner:1.2.3 \
XSPAWNER_PULL=always \
./deploy/cluster.sh default 192.168.1.10 8000
```

`XSPAWNER_PULL` 的三种取值：

| 值 | 行为 |
|---|---|
| `false`（默认） | 本地没有镜像时执行 `./deploy/build.sh` |
| `true` | 本地没有镜像时从 `XSPAWNER_IMAGE` 指向的仓库拉取 |
| `always` | 每次部署都先拉取 |

更新已有集群时，脚本先准备镜像，再停止并删除旧容器，然后使用原有的持久化卷启动新容器。容器替换期间该集群会暂停服务。

> 需要拉取镜像时，`XSPAWNER_IMAGE` 必须是带命名空间的仓库引用，例如 `registry.example.com/my-ns/xspawner:1.2.3`。`XSPAWNER_PULL=true` 会优先使用已经存在的本地镜像。

### 4.4 各仓库地址示例

| 仓库 | 地址写法 | 说明 |
|---|---|---|
| 阿里云 ACR | `<实例访问域名>/<命名空间>/xspawner` | 使用实例控制台显示的仓库地址 |
| Docker Hub | `docker.io/<用户名>/xspawner` 或 `<用户名>/xspawner` | 不写 registry 时自动按 Docker Hub 处理 |
| 自建 registry（HTTPS） | `registry.example.com/<命名空间>/xspawner` | 证书需被宿主机 Docker 信任 |
| 自建 registry（HTTP） | `192.0.2.10:5000/<命名空间>/xspawner` | 需要在 daemon.json 配置 `insecure-registries` |

自建 HTTP 仓库需要在宿主机的 `/etc/docker/daemon.json` 中配置 `insecure-registries`。将仓库地址合并到现有配置，保留 `registry-mirrors` 等其他键。

```json
{
  "insecure-registries": ["192.0.2.10:5000"]
}
```

保存配置后，重启 Docker。

```bash
sudo systemctl restart docker
```

### 4.5 常见错误

| 报错 | 原因 | 处理 |
|---|---|---|
| `unauthorized: authentication required` | 没登录或凭据过期 | `docker login <registry>`，或设置 `XSPAWNER_REGISTRY_USER` / `XSPAWNER_REGISTRY_PASSWORD` |
| `denied: requested access to the resource is denied` | 命名空间/仓库不存在，或账号没有写权限 | 在控制台先创建命名空间和仓库，确认账号权限 |
| `http: server gave HTTP response to HTTPS client` | 私有仓库只提供 HTTP | 把仓库地址加入 `insecure-registries` |
| `x509: certificate signed by unknown authority` | 仓库使用自签证书 | 把 CA 放到 `/etc/docker/certs.d/<registry>/ca.crt` 并重启 Docker |
| `manifest unknown` / `not found` | 标签不存在（还没推成功，或 tag 写错） | `docker manifest inspect <repo>:<tag>` 核对 |
| `toomanyrequests` | Docker Hub 匿名拉取限流 | 登录后拉取，或改用私有仓库/加速器 |

### 4.6 注意事项

- `docker login` 默认把凭据以 base64 存在 `~/.docker/config.json`；共用机器建议配置 credential helper，用完执行 `docker logout <registry>`。
- 推送会额外生成仓库标签（如 `registry.../xspawner:1.2.3`），不会覆盖本地 `xspawner:latest`。同一个标签重复推送会覆盖仓库里的旧镜像，生产环境建议同时打版本号/日期这类不可变标签，并用摘要部署。
- 镜像里不含域名、端口等集群参数，同一个镜像推到仓库后可被任意数量的集群复用。

## 5. 多集群

```bash
./deploy/cluster.sh cluster1 192.168.1.10 8000
./deploy/cluster.sh cluster2 192.168.1.10 9000
```

根服务的默认实例 ID 是 `admin`，可以用 `XSPAWNER_ID` 覆盖。两个集群的管理首页分别为 `http://192.168.1.10:8000/admin` 和 `http://192.168.1.10:9000/admin`。

| 资源 | 命名 |
|---|---|
| 镜像 | `xspawner:latest`（共享） |
| 容器 | `xspawner-<cluster>-admin` |
| 数据卷 | `xspawner-<cluster>-data` |
| 应用卷 | `xspawner-<cluster>-apps` |
| SQLite 文件 | `/data/<cluster>.db` |
| systemd 单元 | `<cluster>-<id>.service` 和 `<cluster>-<id>.socket` |

同一宿主机上的集群名须唯一，由小写英文字母、数字和下划线组成。不同集群可以重复使用逻辑服务 ID，根服务和子服务的监听端口须避免冲突。

直接运行容器时，`XSPAWNER_CLUSTER` 默认取 `default`。

## 6. 服务访问与 TLS

客户端使用部署时指定的 IP 或域名和端口访问管理首页，例如 `http://192.168.1.10:8000/admin`。部署脚本让根服务默认监听 `0.0.0.0`，子服务只监听 `127.0.0.1`，各自使用独立端口。

根服务和子服务在同一台主机上监听不同端口。客户端使用同一个主机名和根服务端口。例如，访问 `http://192.168.1.10:8000/proxy/demo/ping` 时，根服务通过回环接口将请求转发到 `demo` 监听端口上的 `/ping`。每个 `Manager` 都能代理自己子服务树中已登记的服务。客户端可通过根服务上的单段 `/proxy/<id>/` 访问任意层级的子服务，也可通过 `/proxy/<id1>/proxy/<id2>/` 使用子级 `Manager` 的代理。子服务的 `getAddr()` 和 `POST /get_info` 的 `addr` 字段返回根服务上的单段代理地址。内置代理支持 HTTP、SSE 和 WebSocket。[子服务代理](xspawner/docs/TD.md#子服务代理)

需要 HTTPS 时，将根服务证书和私钥的宿主机绝对路径传给部署脚本。脚本以只读方式挂载这两个文件。

```bash
XSPAWNER_SSL=true \
XSPAWNER_CERTFILE=/srv/xspawner/tls/fullchain.pem \
XSPAWNER_KEYFILE=/srv/xspawner/tls/privkey.pem \
    ./deploy/cluster.sh default xspawner.lan 8000
```

根服务终止 TLS。客户端通过 `<scheme>://<host>:<port>/admin` 访问管理首页，通过 `<scheme>://<host>:<port>/proxy/<id>/` 访问子服务首页。`<host>` 可以是域名或 IP。启用 TLS 时，证书须覆盖客户端使用的域名或 IP，两种入口均使用 HTTPS。根服务到子服务的 HTTP、SSE 和 WebSocket 连接均使用回环接口。直接用 `docker run` 部署时，自行挂载文件并把这两个环境变量设为容器内路径。

## 7. 环境变量

镜像不写入集群配置，以下变量全部在运行时传入：

| 变量 | 默认值 | 说明 |
|---|---|---|
| `XSPAWNER_CLUSTER` | `default` | 集群标识，匹配 `[a-z0-9_]+`，用于容器、卷、数据库和日志命名。使用 `cluster.sh` 时由第一个位置参数指定 |
| `XSPAWNER_ID` | `admin` | 根服务实例标识 |
| `XSPAWNER_APP` | `administrator` | 根服务使用的 Web 应用程序；`administrator` 是内置根服务应用程序（`Administrator` 类）。使用 `cluster.sh` 时传入 `administrator` |
| `XSPAWNER_HOST` | `127.0.0.1` | 对外域名或 IP |
| `XSPAWNER_PORT` | `8000` | 根服务监听端口 |
| `XSPAWNER_ACCESS` | `0.0.0.0` | 服务监听地址 |
| `XSPAWNER_SSL` | `false` | 在根服务启用 TLS，须同时提供证书和私钥 |
| `XSPAWNER_LOG` | `false` | 控制入口脚本是否向根服务传入 `--log`。`cluster.sh` 默认传入 `true`。服务始终初始化文件日志 |
| `XSPAWNER_SEVERITY` | `info` | 日志级别 |
| `XSPAWNER_DATA_DIR` | `/data` | 数据库、日志、备份所在目录 |
| `XSPAWNER_APP_DIR` | `/opt/xspawner/user-apps` | 用户应用目录 |
| `XSPAWNER_LIBS` | 空 | 启动时额外安装的 pip 包，逗号分隔 |
| `XSPAWNER_ADDITIONAL` | 空 | 原样传给根服务的附加字符串 |
| `XSPAWNER_PARENT` | 空 | 父服务的实例 ID，根服务留空。集群中的子服务由父服务在同一容器内启动 |
| `XSPAWNER_CERTFILE` / `XSPAWNER_KEYFILE` | 空 | 根服务的证书和私钥。使用 `cluster.sh` 时填写宿主机绝对路径，使用 `docker run` 时填写挂载后的容器内路径 |

以下选项由 Python 服务进程读取。当前容器入口脚本未将它们传入 systemd 服务环境，仅在 `cluster.sh` 或 `docker run` 中设置这些变量时，服务仍使用下表中的默认值。

| 变量 | 默认值 | 说明 |
|---|---|---|
| `XSPAWNER_CHILD_REAP_INTERVAL` | `60` | Manager 子服务巡检间隔（秒）；`0` 关闭巡检 |
| `XSPAWNER_CHILD_DEAD_THRESHOLD` | `3` | 连续探测失败多少次后自动清理该子服务 |
| `XSPAWNER_CHILD_PROBE_TIMEOUT` | `5` | 单次探测 `/get_info` 的超时（秒） |
| `XSPAWNER_SHUTDOWN_GRACE` | `2` | 收到 SIGTERM 后等待在途请求完成的秒数 |

> `XSPAWNER_LIBS` 适合安装带 wheel 的包；需要本地编译的包请在自定义镜像中补 `build-essential`、`python3-dev` 等构建依赖。

镜像仓库相关变量（只影响 `build.sh` / `push.sh` / `pull.sh` / `cluster.sh`，不会传进容器）：

| 变量 | 默认值 | 说明 |
|---|---|---|
| `XSPAWNER_IMAGE` | 通常为 `xspawner:latest` | 本地镜像名；发布构建默认使用 `xspawner:<发布标签>`。自动拉取时须使用仓库引用 |
| `UBUNTU_VERSION` | `20.04` | 源码构建选用的 Ubuntu 基础镜像版本，可设为 `24.04` |
| `XSPAWNER_PULL` | `false` | `true`：本地无镜像时从仓库拉取；`always`：每次部署都拉取 |
| `XSPAWNER_REPO` | 空 | 镜像仓库地址，供 `push.sh` / `pull.sh` 默认使用 |
| `XSPAWNER_TAG` | 空 | 可为发布构建指定标签。单独推送时回退到本地镜像标签，拉取时回退到 `latest` |
| `XSPAWNER_PUSH` | `false` | 通过环境变量发布时设为 `true`，并设置 `XSPAWNER_REPO`；位置参数已指定仓库时自动发布 |
| `XSPAWNER_REGISTRY_USER` | 空 | 仓库用户名；设置后 `push.sh` / `pull.sh` 自动 `docker login` |
| `XSPAWNER_REGISTRY_PASSWORD` | 空 | 仓库密码或访问令牌 |
| `XSPAWNER_REGISTRY_PASSWORD_FILE` | 空 | 从文件读取密码（CI 推荐，避免密码进环境变量） |
| `XSPAWNER_NO_LOGIN` | `false` | `true` 时跳过自动登录，使用本机已有 docker 凭据 |

## 8. 持久化与备份

| 卷 | 容器内路径 | 内容 |
|---|---|---|
| `xspawner-<cluster>-data` | `/data` | SQLite 数据库、日志、备份 |
| `xspawner-<cluster>-apps` | `/opt/xspawner/user-apps` | 上传或安装的用户应用 |
| `xspawner-<cluster>-certs`（手动挂载时可选） | `/opt/xspawner/certs` | 自有证书 |

SQLite 数据库和日志分别位于 `/data/<cluster>.db` 和 `/data/<cluster>.log`。例如，`default` 集群使用 `/data/default.db` 和 `/data/default.log`。

同一集群的服务实例共享数据库文件，各自使用 `t_<服务 ID>` 状态表。子服务配置以 UUID 为主键保存在 `Children` 分组。启动接口和 `/proxy/<child-id>/` 路由使用配置里的逻辑服务 ID。字段和接口见 [Store 技术文档](xspawner/docs/TD.md#store)。

内置根服务应用程序 `administrator`（`Administrator` 类）由核心模块 `xspawner.administrator` 提供，随镜像更新。用户应用从外部应用目录加载，文件保存在应用卷中。`cluster.sh` 根据镜像的 `XSPAWNER_APP_DIR` 确定挂载路径。手动运行镜像时，请把应用卷或 bind mount 目录挂到 `/opt/xspawner/user-apps`。

容器启动时从 SQLite 读取各层子服务的登记，重建并启用 systemd service 和 socket 单元。重建容器时，沿用原集群名、根服务 ID、数据卷和应用卷，使用有效用户应用的登记会自动恢复。旧格式登记需要重新登记，应用名为 `administrator` 的子服务登记会被跳过。

在线备份 SQLite 和应用目录（推荐，运行中也可用）：

```bash
./deploy/backup.sh default
./deploy/backup.sh default ./backups
```

`deploy/backup.sh` 在容器内用 `sqlite3` 的 `.backup` 做一致性备份，并打包用户应用，再把两个文件复制到宿主机的 `backups/` 目录。备份文件同时保留在数据卷的 `/data/backups/` 中。

冷备整个数据卷前请先停止集群容器，完成后再启动。应用卷需另行打包。

```bash
docker run --rm \
    -v xspawner-default-data:/data \
    -v "$PWD":/backup \
    alpine tar czf "/backup/xspawner-default-$(date +%F).tgz" -C /data .
```

## 9. 运维

```bash
# 查看集群容器
docker ps --filter label=xspawner.managed=true

# 查看容器/PID 1
docker logs -f xspawner-default-admin
docker exec xspawner-default-admin ps -p 1 -o comm=

# 根服务的 unit 名为 <cluster>-<id>.service
docker exec xspawner-default-admin systemctl status default-admin.service --no-pager
docker exec xspawner-default-admin systemctl list-units --type=service

# 重启单个集群（保留卷）
docker restart xspawner-default-admin

# 更新镜像后重建 HTTP 集群（保留数据卷和应用卷）
./deploy/build.sh
./deploy/cluster.sh default 192.168.1.10 8000

# 推送镜像到仓库 / 从仓库拉取镜像
./deploy/push.sh registry.example.com/my-ns/xspawner 1.2.3
./deploy/pull.sh registry.example.com/my-ns/xspawner:1.2.3

# 查看镜像摘要（推送/拉取时都会打印，也可事后查询）
docker image inspect --format '{{json .RepoDigests}}' registry.example.com/my-ns/xspawner:1.2.3

# 删除集群（默认保留数据卷和应用卷）
./deploy/remove.sh default

# 删除集群并清除数据卷/应用卷（不可恢复，先备份）
./deploy/remove.sh default --purge

# 只停容器、保留卷
docker stop xspawner-default-admin
```

`cluster.sh` 按本次传入的参数和环境变量创建新容器。重建 HTTPS 集群时，沿用原来的集群名、根服务 ID、对外地址、端口和 `XSPAWNER_ACCESS`，并重新传入 `XSPAWNER_SSL=true`、`XSPAWNER_CERTFILE` 和 `XSPAWNER_KEYFILE`。只需重启时，`docker restart` 会沿用现有容器配置。[服务访问与 TLS](#6-服务访问与-tls)

### 子服务热升级（systemd socket activation）

每个服务的监听端口由 systemd 的 `<cluster>-<id>.socket` 持有，服务进程通过 `LISTEN_FDS` 继承。运行 `systemctl restart <cluster>-<id>.service` 或调用 Administrator 的 `/upgrade_child` 时，新连接由 socket 缓冲，等待新进程接管。

以下命令行流程要求服务环境已具备新版本的依赖。`/upload_app` 负责替换应用文件，`/upgrade_child` 负责重启服务并等待就绪。应用新增 PEP 723 依赖时，可使用管理页 `/upgrade` 上传，在重启前安装声明的依赖并校验应用入口类。[HTTP 路由参考](xspawner/docs/PATH.md#manager)

```bash
# 1) 先更新应用文件（/upload_app，或直接替换应用目录里的文件）
# 2) 触发热升级
curl -sS -X POST -H 'Content-Type: application/json' \
    -d '{"id":"hello"}' http://192.168.1.10:8000/upgrade_child
# => {"id":"hello","pid":123,"addr":"http://192.168.1.10:8000/proxy/hello"}
```

- 旧进程收到 SIGTERM 后停止接收新连接，默认最多等待 2 秒让在途请求完成。通过 systemd 服务环境设置 `XSPAWNER_SHUTDOWN_GRACE` 时，等待时长需小于服务单元的 `TimeoutStopSec=30`。
- 接口会等到新进程 PID 接管后才返回，不会把仍在排空的旧进程 PID 当成成功。
- 新建服务会自动生成 `<cluster>-<id>.socket`。
- 确认端口归属：`ss -ltnp | grep :8935` 应同时看到 systemd（PID 1）和 python 进程。

## 10. 安全与限制

- **管理入口**：管理页面和 API 没有内置身份认证，`/debug` 支持执行 Python。只允许可信设备访问根服务端口。
- **systemd 需要特权**：容器以 `--privileged --cgroupns=host` 运行，systemd 才能作为 PID 1 管理 unit，等价于宿主机 root。只运行可信应用和代码。
- **不再挂载 Docker socket**：集群内的子服务也是同一个容器里的 systemd 服务，不再需要 Docker CLI 或 `/var/run/docker.sock`。
- **仓库凭据**：`push.sh` / `pull.sh` 只从环境变量或密码文件读取凭据，不写命令行；`docker login` 会把凭据以 base64 存进 `~/.docker/config.json`，共用机器上建议配置 credential helper，或用完执行 `docker logout <registry>`。
- **host 网络**：所有集群共享宿主机网络，root 端口和普通服务端口都必须人工规划，不能冲突。
- **Python 3.8 已 EOL**：Ubuntu 20.04 镜像固定了 Python 3.8 可用的依赖版本。新部署可选 Ubuntu 24.04 / Python 3.12。
- **SQLite 单文件**：同一集群共享 `/data/<cluster>.db`；不同集群的数据卷相互隔离。
