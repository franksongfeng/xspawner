# 从源码部署 XSpawner 集群

本指南在 Linux 服务器上从 GitHub 源码构建镜像并首次部署。服务器需要可用的 Docker Engine 20.10+、Git、`curl` 和空闲的 TCP `8000` 端口。以下命令在服务器的同一个 Bash 会话中执行。[从 ACR 部署](ACR_DEPLOY.md) · [手动发布镜像](ACR_PUSH.md)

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

构建需要访问 Ubuntu 基础镜像、APT 和 PyPI。如果下载受限，参见 [镜像加速与软件源配置](DOCKER.md#国内网络--docker-hub-不可达)。

## 2. 启动集群

使用刚构建的版本标签。示例集群为 `default`，根服务监听回环地址。

```bash
CLUSTER=default
PORT=8000

XSPAWNER_IMAGE="$LOCAL_IMAGE" XSPAWNER_PULL=false XSPAWNER_ACCESS=127.0.0.1 \
    ./deploy/cluster.sh "$CLUSTER" 127.0.0.1 "$PORT"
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
