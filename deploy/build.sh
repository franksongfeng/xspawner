#!/bin/bash
# 构建所有集群共用的 xspawner 镜像。
#
# 用法:
#   XSPAWNER_IMAGE=xspawner:latest ./deploy/build.sh
#   UBUNTU_VERSION=24.04 ./deploy/build.sh
#   bash deploy/build.sh <repo> [tag]
#
# 国内网络可选用：
#   APT_MIRROR=http://mirrors.aliyun.com/ubuntu \
#   PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/ \
#   ./deploy/build.sh
#
# 发布时，默认从项目版本生成本地和远端标签。
set -euo pipefail

cd "$(dirname "$0")/.."
source deploy/lib-image.sh

if [ "${1:-}" = "--help" ] || [ "${1:-}" = "-h" ]; then
    echo "usage: $0 [<repo> [tag]]"
    exit 0
fi
[ "$#" -le 2 ] || img::die "用法: $0 [<repo> [tag]]"

PUSH="${XSPAWNER_PUSH:-false}"
REPO="${XSPAWNER_REPO:-}"
if [ "$#" -gt 0 ]; then
    REPO="$1"
    PUSH=true
fi

IMAGE="${XSPAWNER_IMAGE:-${XSPAWNER_DEFAULT_IMAGE}}"
if [ "${PUSH}" = "true" ]; then
    [ -n "${REPO}" ] || img::die "请指定发布仓库，或设置 XSPAWNER_REPO"
    img::resolve_repo "${REPO}"
    TAG="${2:-${IMG_TAG:-${XSPAWNER_TAG:-}}}"
    if [ -z "${TAG}" ] && [ -n "${XSPAWNER_IMAGE:-}" ]; then
        img::parse_ref "${XSPAWNER_IMAGE}"
        TAG="${IMG_TAG}"
    fi
    if [ -z "${TAG}" ]; then
        TAG=$(sed -nE 's/^__version__[[:space:]]*=[[:space:]]*"([^"]+)"[[:space:]]*$/\1/p' \
            xspawner/__version__.py)
        img::valid_tag "${TAG}" || img::die "无法从 xspawner/__version__.py 读取有效的镜像标签"
    fi
    img::valid_tag "${TAG}" || img::die "非法标签: ${TAG}"
    IMAGE="${XSPAWNER_IMAGE:-xspawner:${TAG}}"
fi

UBUNTU_VERSION="${UBUNTU_VERSION:-20.04}"
case "${UBUNTU_VERSION}" in
    20.04|24.04) ;;
    *) echo "Unsupported Ubuntu version: ${UBUNTU_VERSION} (expected 20.04 or 24.04)" >&2; exit 1 ;;
esac
BASE_IMAGE="ubuntu:${UBUNTU_VERSION}"

args=(--build-arg "UBUNTU_VERSION=${UBUNTU_VERSION}")
if [ -n "${APT_MIRROR:-}" ]; then
    args+=(--build-arg "APT_MIRROR=${APT_MIRROR}")
fi
if [ -n "${PIP_INDEX_URL:-}" ]; then
    args+=(--build-arg "PIP_INDEX_URL=${PIP_INDEX_URL}")
fi

if ! docker image inspect "${BASE_IMAGE}" >/dev/null 2>&1; then
    echo "base image ${BASE_IMAGE} not found, pulling..."
    if ! docker pull "${BASE_IMAGE}"; then
        echo "failed to pull ${BASE_IMAGE}." >&2
        echo "Configure a Docker registry mirror, or pull a mirror image and tag it as ${BASE_IMAGE}." >&2
        echo "See the '国内网络 / Docker Hub 不可达' section in DOCKER.md." >&2
        exit 1
    fi
fi

# 不强制 --pull，允许使用预先下载并标记的本地基础镜像。
docker build "${args[@]}" -t "${IMAGE}" -f Dockerfile .
echo "built ${IMAGE}"

if [ "${PUSH}" = "true" ]; then
    XSPAWNER_IMAGE="${IMAGE}" XSPAWNER_REPO="${REPO}" bash deploy/push.sh "${TAG}"
fi
