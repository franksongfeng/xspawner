# 阿里云 ACR 镜像仓库

XSpawner 的容器镜像存放在 ACR 的 `lepli/xspawner` 仓库。完整流程见[从 ACR 部署](ACR_DEPLOY.md)和[推送镜像到 ACR](ACR_PUSH.md)。

## 1. 选择仓库域名并登录

按客户端所在的网络设置 `REGISTRY`。在公网访问时使用公网域名，在可访问 ACR VPC 端点的 ECS 实例上可使用内网域名。后续镜像名称与登录命令使用同一个 `REGISTRY`。

| 访问方式 | 仓库域名 |
| --- | --- |
| 公网 | `crpi-m4bj6bz4tut6oeyx.cn-hangzhou.personal.cr.aliyuncs.com` |
| VPC 内网 | `crpi-m4bj6bz4tut6oeyx-vpc.cn-hangzhou.personal.cr.aliyuncs.com` |

```bash
REGISTRY=crpi-m4bj6bz4tut6oeyx.cn-hangzhou.personal.cr.aliyuncs.com
ACR_USER=franksongfeng
docker login --username "$ACR_USER" "$REGISTRY"
```

将 `ACR_USER` 替换为有相应仓库权限的账户名，在 Docker 提示时输入 ACR 访问凭证密码。可在 ACR 的访问凭证页面修改密码。

使用 RAM 用户登录时，企业别名应避免使用半角句号（`.`）。

## 2. 拉取镜像

在同一个 Bash 会话中将 `VERSION` 设为已发布的标签，再拉取镜像。

```bash
VERSION=0.8.14
IMAGE="$REGISTRY/lepli/xspawner:$VERSION"
docker pull "$IMAGE"
```

## 3. 推送本地镜像

将 `VERSION` 设为要发布的标签，并将 `LOCAL_IMAGE` 设为已经构建的本地镜像名或镜像 ID。

```bash
VERSION=0.8.14
LOCAL_IMAGE="xspawner:$VERSION"
IMAGE="$REGISTRY/lepli/xspawner:$VERSION"
docker tag "$LOCAL_IMAGE" "$IMAGE"
docker push "$IMAGE"
```
