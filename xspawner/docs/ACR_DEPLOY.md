# 从 ACR 部署 XSpawner 集群

在 Linux 服务器上从 ACR 的 `lepli/xspawner` 仓库拉取已发布镜像并启动集群。服务器需要 Docker Engine 20.10+、`curl`、空闲的 TCP `8000` 端口和有拉取权限的 ACR 账户。以下命令在服务器的同一个 Bash 会话中执行。[推送镜像到 ACR](ACR_PUSH.md) · [从源码部署](SRC_DEPLOY.md)

## 1. 登录并拉取镜像

选择 ACR 中实际已发布的 `0.8.20` 或更高版本。本指南使用从 `0.8.20` 起提供的 `/admin` 管理首页。按服务器所在的网络选择 `REGISTRY`，并将 `ACR_USER` 替换为有拉取权限的账户名。[ACR 镜像仓库](ACR.md#1-选择仓库域名并登录)

```bash
read -r -p '已发布的 ACR 镜像标签 ' VERSION
REGISTRY=crpi-m4bj6bz4tut6oeyx.cn-hangzhou.personal.cr.aliyuncs.com
IMAGE="$REGISTRY/lepli/xspawner:$VERSION"
ACR_USER=franksongfeng
docker login --username "$ACR_USER" "$REGISTRY"
```
在 Docker 提示时输入 ACR 访问凭证密码，再拉取镜像并查看镜像元数据。

```bash
docker pull "$IMAGE"
docker image inspect "$IMAGE" --format '{{.Os}}/{{.Architecture}} {{json .RepoDigests}}'
```

核对镜像架构与服务器匹配，并确认摘要与发布记录一致。

## 2. 启动集群

使用刚拉取的镜像启动集群。示例集群为 `default`，根服务实例 ID 为 `admin`。将 `HOST` 设为客户端访问的域名，将 `CERTFILE` 和 `KEYFILE` 设为宿主机上可读的证书链和私钥的绝对路径。证书须覆盖 `HOST`。

```bash
CLUSTER=default
ROOT_ID=admin
NAME="xspawner-${CLUSTER}-admin"
DATA_VOLUME="xspawner-${CLUSTER}-data"
APP_VOLUME="xspawner-${CLUSTER}-apps"
ACCESS=0.0.0.0
HOST=xspawner.com
ROOT_PORT=8000
CERTFILE=/etc/ssl/certs/xspawner.com.crt
KEYFILE=/etc/ssl/private/xspawner.com.key

docker run -d --name "$NAME" \
    --label xspawner.managed=true --label "xspawner.cluster=$CLUSTER" --label xspawner.role=root \
    --network host --privileged --cgroupns=host \
    --stop-signal SIGRTMIN+3 --stop-timeout 30 --restart unless-stopped \
    --tmpfs /run --tmpfs /run/lock --tmpfs /tmp \
    -e "XSPAWNER_CLUSTER=$CLUSTER" -e "XSPAWNER_ID=$ROOT_ID" -e XSPAWNER_APP=administrator \
    -e "XSPAWNER_PORT=$ROOT_PORT" \
    -e "XSPAWNER_HOST=$HOST" -e "XSPAWNER_ACCESS=$ACCESS" \
    -e XSPAWNER_LOG=true -e XSPAWNER_SEVERITY=info \
    -e XSPAWNER_SSL=true \
    -e XSPAWNER_CERTFILE=/opt/xspawner/certs/root.crt \
    -e XSPAWNER_KEYFILE=/opt/xspawner/certs/root.key \
    --mount "type=bind,source=$CERTFILE,target=/opt/xspawner/certs/root.crt,readonly" \
    --mount "type=bind,source=$KEYFILE,target=/opt/xspawner/certs/root.key,readonly" \
    -v "$DATA_VOLUME:/data" \
    -v "$APP_VOLUME:/opt/xspawner/user-apps" \
    "$IMAGE"
```

证书链和私钥以只读方式挂载。重建已有集群时，用 `docker stop -t 30 "$NAME" && docker rm "$NAME"` 停止并删除同名容器，再运行上面的命令，沿用原数据卷和应用卷。[持久化与备份](../../DOCKER.md#8-持久化与备份)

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
