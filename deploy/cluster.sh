#!/bin/bash
# 在同一台服务器上部署一个 administrator 服务集群。
#
# 一个集群 = 一个容器 = 根 administrator + 它管理的全部服务。
# 所有集群复用同一个 xspawner 镜像，不使用 Docker Compose。
#
# 用法:
#   ./deploy/cluster.sh <cluster> <host> <root-port>
#
# 例:
#   ./deploy/cluster.sh default example.com 8000
#
# 前置条件:
#   Docker Engine 20.10+（无需 Compose）
#
# 镜像来源:
#   默认用本地 XSPAWNER_IMAGE，缺失时 ./deploy/build.sh 构建；
#   XSPAWNER_PULL=true 改为从镜像仓库拉取，XSPAWNER_PULL=always 每次部署都拉取。
set -euo pipefail

if [ "$#" -ne 3 ]; then
    echo "usage: $0 <cluster> <host> <root-port>" >&2
    exit 1
fi

CLUSTER="$1"
HOST="${2,,}"
ROOT_PORT="$3"

if [ -z "${HOST}" ]; then
    echo "host must not be empty" >&2
    exit 1
fi
if ! [[ "${HOST}" =~ ^[A-Za-z0-9._-]+$ ]]; then
    echo "invalid host (use a domain or IPv4 address, without scheme/path): ${HOST}" >&2
    exit 1
fi

is_port() {
    [[ "$1" =~ ^[0-9]+$ ]] && [ "$1" -ge 1 ] && [ "$1" -le 65535 ]
}

if ! is_port "${ROOT_PORT}"; then
    echo "invalid root port: ${ROOT_PORT}" >&2
    exit 1
fi

cd "$(dirname "$0")/.."
source deploy/lib-cluster.sh
validate_cluster_name "$CLUSTER"

IMAGE="${XSPAWNER_IMAGE:-xspawner:latest}"
NAME="xspawner-${CLUSTER}-admin"
DATA_VOLUME="xspawner-${CLUSTER}-data"
APP_VOLUME="xspawner-${CLUSTER}-apps"
ACCESS="${XSPAWNER_ACCESS:-0.0.0.0}"
ROOT_ID="${XSPAWNER_ID:-admin}"
if ! [[ "${ROOT_ID}" =~ ^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}$ ]]; then
    echo "invalid administrator instance ID: ${ROOT_ID}" >&2
    exit 1
fi

SCHEME=http
tls_args=()
if [ "${XSPAWNER_SSL:-false}" = "true" ]; then
    CERTFILE="${XSPAWNER_CERTFILE:-}"
    KEYFILE="${XSPAWNER_KEYFILE:-}"
    if [[ "$CERTFILE" != /* || "$KEYFILE" != /* ]] \
        || [ ! -f "$CERTFILE" ] || [ ! -r "$CERTFILE" ] \
        || [ ! -f "$KEYFILE" ] || [ ! -r "$KEYFILE" ]; then
        echo "XSPAWNER_SSL=true requires absolute paths to readable XSPAWNER_CERTFILE and XSPAWNER_KEYFILE files" >&2
        exit 1
    fi
    SCHEME=https
    tls_args=(
        --volume "$CERTFILE:/opt/xspawner/certs/root.crt:ro"
        --volume "$KEYFILE:/opt/xspawner/certs/root.key:ro"
        --env XSPAWNER_SSL=true
        --env XSPAWNER_CERTFILE=/opt/xspawner/certs/root.crt
        --env XSPAWNER_KEYFILE=/opt/xspawner/certs/root.key
    )
fi

# ── 1. 所有集群共用的镜像 ─────────────────────────────────────────────────
# 默认：本地没有 XSPAWNER_IMAGE 时用 ./deploy/build.sh 构建。
# XSPAWNER_PULL=true   本地没有时从镜像仓库拉取（XSPAWNER_IMAGE 需为仓库引用）
# XSPAWNER_PULL=always 每次部署都拉取，用于仓库里已有新镜像的滚动升级
PULL_MODE="${XSPAWNER_PULL:-false}"
case "${PULL_MODE}" in
    true|always|false) ;;
    *)
        echo "invalid XSPAWNER_PULL: ${PULL_MODE} (use true | always | false)" >&2
        exit 1
        ;;
esac

if [ "${PULL_MODE}" = "always" ] || ! docker image inspect "${IMAGE}" >/dev/null 2>&1; then
    if [ "${PULL_MODE}" = "false" ]; then
        ./deploy/build.sh
    else
        case "${IMAGE}" in
            */*) ;;
            *)
                echo "XSPAWNER_PULL=${PULL_MODE} 需要把 XSPAWNER_IMAGE 设为镜像仓库引用，" >&2
                echo "例如 XSPAWNER_IMAGE=registry.example.com/my-ns/xspawner:1.2.3；当前为 ${IMAGE}" >&2
                exit 1
                ;;
        esac
        ./deploy/pull.sh --no-retag "${IMAGE}"
    fi
fi

# ── 2. 持久化卷 ───────────────────────────────────────────────────────────
APP_PATH=$(docker image inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "${IMAGE}" \
    | sed -n -e 's/^XSPAWNER_APP_DIR=//p' -e 's/^XSPAWNER_PLUGIN_DIR=//p')
APP_PATH="${APP_PATH:-/opt/xspawner/xspawner/plugins}"
if ! docker volume inspect "${APP_VOLUME}" >/dev/null 2>&1 \
        && docker volume inspect "xspawner-${CLUSTER}-plugins" >/dev/null 2>&1; then
    APP_VOLUME="xspawner-${CLUSTER}-plugins"
fi
docker volume create "${DATA_VOLUME}" >/dev/null
docker volume create "${APP_VOLUME}" >/dev/null

# ── 3. 启动/重建集群容器 ──────────────────────────────────────────────────
if docker inspect "${NAME}" >/dev/null 2>&1; then
    docker stop -t 30 "${NAME}" >/dev/null
    docker rm "${NAME}" >/dev/null
fi

env_args=(
    --env "XSPAWNER_CLUSTER=${CLUSTER}"
    --env "XSPAWNER_ID=${ROOT_ID}"
    --env "XSPAWNER_APP=administrator"
    --env "XSPAWNER_HOST=${HOST}"
    --env "XSPAWNER_PORT=${ROOT_PORT}"
    --env "XSPAWNER_ACCESS=${ACCESS}"
    --env "XSPAWNER_LOG=${XSPAWNER_LOG:-true}"
    --env "XSPAWNER_SEVERITY=${XSPAWNER_SEVERITY:-info}"
    --env "XSPAWNER_DATA_DIR=/data"
)
if [ -n "${XSPAWNER_LIBS:-}" ]; then
    env_args+=(--env "XSPAWNER_LIBS=${XSPAWNER_LIBS}")
fi
if [ -n "${XSPAWNER_ADDITIONAL:-}" ]; then
    env_args+=(--env "XSPAWNER_ADDITIONAL=${XSPAWNER_ADDITIONAL}")
fi
# Manager 子服务巡检参数（见 xspawner/xspawner.py）
if [ -n "${XSPAWNER_CHILD_REAP_INTERVAL:-}" ]; then
    env_args+=(--env "XSPAWNER_CHILD_REAP_INTERVAL=${XSPAWNER_CHILD_REAP_INTERVAL}")
fi
if [ -n "${XSPAWNER_CHILD_DEAD_THRESHOLD:-}" ]; then
    env_args+=(--env "XSPAWNER_CHILD_DEAD_THRESHOLD=${XSPAWNER_CHILD_DEAD_THRESHOLD}")
fi
if [ -n "${XSPAWNER_CHILD_PROBE_TIMEOUT:-}" ]; then
    env_args+=(--env "XSPAWNER_CHILD_PROBE_TIMEOUT=${XSPAWNER_CHILD_PROBE_TIMEOUT}")
fi
if [ -n "${XSPAWNER_SHUTDOWN_GRACE:-}" ]; then
    env_args+=(--env "XSPAWNER_SHUTDOWN_GRACE=${XSPAWNER_SHUTDOWN_GRACE}")
fi

docker run -d \
    --name "${NAME}" \
    --label xspawner.managed=true \
    --label "xspawner.cluster=${CLUSTER}" \
    --label xspawner.role=root \
    --network host \
    --privileged \
    --cgroupns=host \
    --stop-signal SIGRTMIN+3 \
    --stop-timeout 30 \
    --tmpfs /run \
    --tmpfs /run/lock \
    --tmpfs /tmp \
    --restart unless-stopped \
    "${env_args[@]}" \
    "${tls_args[@]}" \
    --volume "${APP_VOLUME}:${APP_PATH}" \
    --volume "${DATA_VOLUME}:/data" \
    "${IMAGE}" >/dev/null

echo "cluster ${CLUSTER} started"
echo "  image     : ${IMAGE}"
echo "  container : ${NAME}"
echo "  host      : ${HOST}"
echo "  root port : ${ROOT_PORT}"
echo "  access    : ${ACCESS}"
echo "  UI        : ${SCHEME}://${HOST}:${ROOT_PORT}/"
