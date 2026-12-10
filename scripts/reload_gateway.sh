#!/bin/sh
# 让网关重新读配置：LiteLLM 只在启动时读配置文件，所以重启它，再等到它健康。
#   scripts/reload_gateway.sh <网关地址> [容器名]
# 不给容器名就重启正式环境的 litellm 服务（由主控执行）；给了就只重启那个容器（开发用的假网关）。
set -eu
url="${1:?用法：scripts/reload_gateway.sh <网关地址> [容器名]}"
container="${2:-}"
repo="$(cd "$(dirname "$0")/.." && pwd)"
if [ -n "$container" ]; then
    docker restart "$container" >/dev/null
else
    # COMPOSE_CMD 由 Makefile 传进来（带着各工作流的编排文件）；单独跑脚本时用缺省的。
    (cd "$repo" && ${COMPOSE_CMD:-docker compose} restart litellm)
fi
tries=0
until curl -fsS -m 3 "$url/health/liveliness" >/dev/null 2>&1; do
    tries=$((tries + 1))
    if [ "$tries" -gt 90 ]; then echo "网关 90 秒没起来，看它的日志"; exit 1; fi
    sleep 1
done
echo "网关已经重新读了配置。"
