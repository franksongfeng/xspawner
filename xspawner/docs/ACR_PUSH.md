# 推送 XSpawner 镜像到 ACR

在 Linux 服务器的 XSpawner 源码根目录执行以下命令，使用同一个 Bash 会话。服务器需要 Docker Engine 20.10+、Docker Buildx 和有推送权限的 ACR 账户。

## 1. 构建本地镜像

示例使用 Ubuntu 24.04。`VERSION` 取自当前源码，本地镜像和 ACR 镜像使用同一个版本标签。`REGISTRY` 按服务器所在的网络选择。[ACR 镜像仓库](ACR.md#1-选择仓库域名并登录)

```bash
VERSION=$(awk -F '"' '/^__version__ = / {print $2}' xspawner/__version__.py)
LOCAL_IMAGE="xspawner:$VERSION"
REGISTRY=crpi-m4bj6bz4tut6oeyx.cn-hangzhou.personal.cr.aliyuncs.com
IMAGE="$REGISTRY/lepli/xspawner:$VERSION"

UBUNTU_VERSION=24.04 XSPAWNER_IMAGE="$LOCAL_IMAGE" XSPAWNER_PUSH=false bash deploy/build.sh
```

## 2. 登录 ACR

```bash
ACR_USER=franksongfeng
docker login --username "$ACR_USER" "$REGISTRY"
```

将 `ACR_USER` 替换为有推送权限的账户名，在 Docker 提示时输入 ACR 访问凭证密码。

## 3. 打标签并推送

```bash
docker tag "$LOCAL_IMAGE" "$IMAGE"
docker push "$IMAGE"
```

## 4. 核对远端镜像

```bash
docker buildx imagetools inspect "$IMAGE"
```

确认远端摘要与 `docker push` 最后输出的 `digest` 一致，并记录版本标签、镜像架构和摘要。部署时将 `VERSION` 设为本次发布的标签。[从 ACR 部署](ACR_DEPLOY.md)
