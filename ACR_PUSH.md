# 推送 XSpawner 镜像到 ACR

在装有 Docker 的 Linux 服务器上，进入要发布的 XSpawner 源码根目录。使用有 ACR 推送权限的账户。以下命令在同一个 Bash 会话中执行。

## 1. 构建本地镜像

从当前源码读取 `VERSION`，为本地镜像和 ACR 的 `lepli/xspawner` 镜像使用同一个标签。使用 ACR VPC 内网地址时，将 `REGISTRY` 换成实例提供的内网域名。[ACR 仓库说明](xspawner/docs/ACR.md)

```bash
VERSION=$(awk -F '"' '/^__version__ = / {print $2}' xspawner/__version__.py)
LOCAL_IMAGE="xspawner:$VERSION"
REGISTRY=crpi-m4bj6bz4tut6oeyx.cn-hangzhou.personal.cr.aliyuncs.com
IMAGE="$REGISTRY/lepli/xspawner:$VERSION"

docker build --build-arg UBUNTU_VERSION=24.04 -t "$LOCAL_IMAGE" .
```

## 2. 登录 ACR

```bash
ACR_USER=franksongfeng
docker login --username "$ACR_USER" "$REGISTRY"
```

在 Docker 提示时输入 ACR 密码。

## 3. 打标签并推送

```bash
docker tag "$LOCAL_IMAGE" "$IMAGE"
docker push "$IMAGE"
```

## 4. 核对远端镜像

```bash
docker buildx imagetools inspect "$IMAGE"
```

确认远端摘要与 `docker push` 最后输出的 `digest` 一致，并记录版本标签、镜像架构和摘要。部署时将 `VERSION` 设为本次发布的标签，拉取后核对镜像架构与服务器匹配，摘要与发布记录一致。[从 ACR 部署](ACR_DEPLOY.md) · [从源码部署](SRC_DEPLOY.md)
