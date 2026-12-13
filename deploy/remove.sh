#!/bin/bash
# 删除一个 xspawner 集群。
#
# 默认删除容器，保留数据卷和应用卷。
# 加 --purge 才会删除命名卷（不可恢复，请先备份）。
#
# 用法:
#   ./deploy/remove.sh <cluster>
#   ./deploy/remove.sh <cluster> --purge
set -euo pipefail

if [ "$#" -lt 1 ]; then
    echo "usage: $0 <cluster> [--purge]" >&2
    exit 1
fi

CLUSTER="$1"
shift

PURGE=false
for arg in "$@"; do
    case "${arg}" in
        --purge) PURGE=true ;;
        *)
            echo "unknown option: ${arg}" >&2
            echo "usage: $0 <cluster> [--purge]" >&2
            exit 1
            ;;
    esac
done

cd "$(dirname "$0")/.."
source deploy/lib-cluster.sh
validate_cluster_name "$CLUSTER"

if [ "${PURGE}" = "true" ]; then
    echo "WARNING: --purge will delete data, apps and certs volumes" >&2
fi

NAME="xspawner-${CLUSTER}-admin"
if docker inspect "${NAME}" >/dev/null 2>&1; then
    # 先按容器 stop signal 正常停止 systemd，再强制移除，避免直接 kill。
    docker stop -t 30 "${NAME}" >/dev/null 2>&1 || true
    docker rm -fv "${NAME}" >/dev/null
    echo "removed container ${NAME}"
else
    echo "container ${NAME} not found"
fi

if [ "${PURGE}" = "true" ]; then
    for suffix in data apps plugins certs; do
        volume="xspawner-${CLUSTER}-${suffix}"
        if docker volume inspect "${volume}" >/dev/null 2>&1; then
            docker volume rm "${volume}" >/dev/null
            echo "removed volume ${volume}"
        fi
    done
else
    echo "volumes retained:"
    for suffix in data apps plugins certs; do
        volume="xspawner-${CLUSTER}-${suffix}"
        if docker volume inspect "${volume}" >/dev/null 2>&1; then
            echo "  ${volume}"
        fi
    done
    echo "use --purge to delete them"
fi

echo "cluster ${CLUSTER} removed"
