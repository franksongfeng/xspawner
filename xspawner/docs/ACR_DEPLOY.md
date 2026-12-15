# 从 ACR 部署 XSpawner 集群

本指南在 Linux 服务器上从阿里云 `lepli/xspawner` 拉取已发布镜像并首次部署。服务器需要可用的 Docker Engine 20.10+、`curl`、空闲的 TCP `8000` 端口，以及 ACR 拉取权限。以下命令在服务器的同一个 Bash 会话中执行。[手动发布镜像](ACR_PUSH.md) · [从源码部署](SRC_DEPLOY.md)

## 1. 登录并拉取镜像

`VERSION` 填写实际已发布的版本标签。示例使用 `0.8.14`。

```bash
VERSION=0.8.14
REGISTRY=crpi-m4bj6bz4tut6oeyx.cn-hangzhou.personal.cr.aliyuncs.com
IMAGE="$REGISTRY/lepli/xspawner:$VERSION"
ACR_USER=franksongfeng
docker login --username "$ACR_USER" "$REGISTRY"
```
在 Docker 提示时输入 ACR 密码。
然后拉取镜像。

```bash
docker pull "$IMAGE"
docker image inspect "$IMAGE" --format '{{.Os}}/{{.Architecture}} {{json .RepoDigests}}'
```

核对镜像架构与服务器匹配，镜像摘要与发布时记录的一致。使用 ACR VPC 内网地址时，将 `REGISTRY` 换成实例提供的内网域名。[ACR 仓库说明](ACR.md)

## 2. 启动集群

直接使用拉取的版本标签启动容器。示例集群为 `default`，根服务在 `xspawner.com:8000` 提供 HTTPS。 `CERTFILE` 和 `KEYFILE` 为服务器上实际的证书链和私钥文件路径。证书须覆盖 `xspawner.com`。

```bash
CLUSTER=default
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
    --stop-timeout 30 --restart unless-stopped \
    --tmpfs /run --tmpfs /run/lock --tmpfs /tmp \
    -e "XSPAWNER_CLUSTER=$CLUSTER" -e "XSPAWNER_PORT=$ROOT_PORT" \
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

如果同名容器已经启动，用 `docker stop "$NAME" && docker rm "$NAME"` 删除容器，再用上面的命令重建。命名的数据卷和应用卷可以继续使用。

## 3. 验证并访问

先在服务器上验证 HTTPS。以下命令连接回环地址，同时使用实际域名校验证书。

```bash
curl -fsS --noproxy '*' --retry 10 --retry-connrefused --max-time 5 \
    --resolve "$HOST:$ROOT_PORT:127.0.0.1" \
    -o /dev/null -w 'HTTP %{http_code}\n' "https://$HOST:$ROOT_PORT/"
```

服务器本机返回 `HTTP 200` 后，从受信任的客户端打开 [https://xspawner.com:8000/](https://xspawner.com:8000/)。若服务器本机验证失败，可检查根服务日志。

```bash
docker exec "$NAME" journalctl -u "${CLUSTER}-admin.service" -n 50 --no-pager
```

如果服务器本机访问正常而客户端超时，检查域名解析、防火墙及云安全组对 TCP `8000` 的放行范围。管理入口仅向可信设备开放。[服务访问与 TLS](../../DOCKER.md#6-服务访问与-tls) · [容器运维](../../DOCKER.md#9-运维)
