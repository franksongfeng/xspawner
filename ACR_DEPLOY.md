# 从 ACR 部署 XSpawner 集群

本指南在 Linux 服务器上从阿里云 `lepli/xspawner` 拉取已发布镜像并首次部署。服务器需要可用的 Docker Engine 20.10+、`curl`、空闲的 TCP `8000` 端口，以及 ACR 拉取权限。以下命令在服务器的同一个 Bash 会话中执行。[手动发布镜像](ACR_PUSH.md) · [从源码部署](SRC_DEPLOY.md)

## 1. 登录并拉取镜像

`VERSION` 填写实际已发布的版本标签。示例使用 `0.8.12`。

```bash
VERSION=0.8.12
REGISTRY=crpi-m4bj6bz4tut6oeyx.cn-hangzhou.personal.cr.aliyuncs.com
REMOTE_IMAGE="$REGISTRY/lepli/xspawner:$VERSION"

read -r -p 'ACR 用户名: ' ACR_USER
docker login --username "$ACR_USER" "$REGISTRY"
docker pull "$REMOTE_IMAGE"
docker image inspect "$REMOTE_IMAGE" --format '{{.Os}}/{{.Architecture}} {{json .RepoDigests}}'
```

核对镜像架构与服务器匹配，镜像摘要与发布时记录的一致。使用 ACR VPC 内网地址时，将 `REGISTRY` 换成实例提供的内网域名。[ACR 仓库说明](xspawner/docs/ACR.md)

## 2. 启动集群

直接使用拉取的版本标签启动容器。示例集群为 `default`，根服务监听回环地址。

```bash
CLUSTER=default
PORT=8000
CONTAINER="xspawner-${CLUSTER}-admin"

docker run -d --name "$CONTAINER" \
    --label xspawner.managed=true --label "xspawner.cluster=$CLUSTER" --label xspawner.role=root \
    --network host --privileged --cgroupns=host \
    --stop-timeout 30 --restart unless-stopped \
    --tmpfs /run --tmpfs /run/lock --tmpfs /tmp \
    -e "XSPAWNER_CLUSTER=$CLUSTER" -e "XSPAWNER_PORT=$PORT" \
    -e XSPAWNER_HOST=127.0.0.1 -e XSPAWNER_ACCESS=127.0.0.1 -e XSPAWNER_LOG=true \
    -v "xspawner-${CLUSTER}-data:/data" \
    -v "xspawner-${CLUSTER}-apps:/opt/xspawner/user-apps" \
    "$REMOTE_IMAGE"
```

## 3. 验证并访问

在服务器上验证管理首页返回 `HTTP 200`。

```bash
curl -fsS --noproxy '*' --retry 10 --retry-connrefused --max-time 5 \
    -o /dev/null -w 'HTTP %{http_code}\n' "http://127.0.0.1:$PORT/"
```

从本地电脑建立 SSH 隧道，然后打开 [http://127.0.0.1:8000/](http://127.0.0.1:8000/)。将 `user@server` 换成实际登录地址。

```bash
ssh -N -L 127.0.0.1:8000:127.0.0.1:8000 user@server
```

局域网直连和 TLS 配置见 [局域网访问](DOCKER.md#6-局域网访问)。更新集群、保留卷和查看日志见 [容器运维](DOCKER.md#9-运维)。
