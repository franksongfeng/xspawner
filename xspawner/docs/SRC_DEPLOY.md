# 从源码部署 XSpawner 集群

在 Linux 服务器上从 GitHub 获取源码、构建镜像并启动集群。服务器需要 Docker Engine 20.10+、Git、`curl` 和空闲的 TCP `8000` 端口。以下命令在服务器的同一个 Bash 会话中执行。[从 ACR 部署](ACR_DEPLOY.md) · [推送镜像到 ACR](ACR_PUSH.md)

## 1. 构建镜像

获取要部署的源码。示例使用 Ubuntu `24.04`，本地镜像使用项目版本标签。

```bash
git clone https://github.com/franksongfeng/xspawner.git "$HOME/xspawner"
cd "$HOME/xspawner"
chmod +x deploy/*.sh

VERSION=$(awk -F '"' '/^__version__ = / {print $2}' xspawner/__version__.py)
LOCAL_IMAGE="xspawner:$VERSION"
UBUNTU_VERSION=24.04 XSPAWNER_IMAGE="$LOCAL_IMAGE" XSPAWNER_PUSH=false ./deploy/build.sh
```

构建需要访问 Ubuntu 基础镜像、APT 和 PyPI。如果下载受限，参见[镜像加速与软件源配置](../../DOCKER.md#国内网络--docker-hub-不可达)。

## 2. 启动集群

使用刚构建的镜像启动集群。示例集群为 `default`，根服务实例 ID 为 `admin`。将 `HOST` 设为客户端访问的域名，将 `CERTFILE` 和 `KEYFILE` 设为宿主机上可读的证书链和私钥的绝对路径。证书须覆盖 `HOST`。

```bash
CLUSTER=default
ROOT_ID=admin
NAME="xspawner-${CLUSTER}-admin"
ACCESS=0.0.0.0
HOST=xspawner.com
ROOT_PORT=8000
CERTFILE=/etc/ssl/certs/xspawner.com.crt
KEYFILE=/etc/ssl/private/xspawner.com.key

XSPAWNER_IMAGE="$LOCAL_IMAGE" XSPAWNER_PULL=false XSPAWNER_ID="$ROOT_ID" XSPAWNER_ACCESS="$ACCESS" \
    XSPAWNER_SSL=true XSPAWNER_CERTFILE="$CERTFILE" XSPAWNER_KEYFILE="$KEYFILE" \
    ./deploy/cluster.sh "$CLUSTER" "$HOST" "$ROOT_PORT"
```

证书链和私钥以只读方式挂载。脚本将数据卷和应用卷分别挂载到 `/data` 和 `/opt/xspawner/user-apps`。重建已有集群时，脚本会替换同名容器并沿用这两个卷。[持久化与备份](../../DOCKER.md#8-持久化与备份)

## 3. 验证并访问

先在服务器上验证 HTTPS。以下命令连接回环地址，同时使用实际域名校验证书。

```bash
curl -fsS --noproxy '*' --retry 10 --retry-connrefused --max-time 5 \
    --resolve "$HOST:$ROOT_PORT:127.0.0.1" \
    -o /dev/null -w 'HTTP %{http_code}\n' "https://$HOST:$ROOT_PORT/admin"
```

服务器本机返回 `HTTP 200` 后，从可信客户端打开 `https://<HOST>:<ROOT_PORT>/admin`。如果本机验证失败，查看根服务日志。

```bash
docker exec "$NAME" journalctl -u "${CLUSTER}-${ROOT_ID}.service" -n 50 --no-pager
```

如果服务器本机访问正常而客户端超时，检查域名解析、防火墙及云安全组对 TCP `8000` 的放行范围。管理入口仅向可信设备开放。[服务访问与 TLS](../../DOCKER.md#6-服务访问与-tls) · [容器运维](../../DOCKER.md#9-运维)
