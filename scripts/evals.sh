#!/bin/sh
# 跑评测命令行的小包装：载入网关的备课密钥（不读 .env），没给 DATABASE_URL 就连本机的一次性库。
#   scripts/evals.sh <子命令> [参数...]        等同 python -m backend.evals <子命令> [参数...]
set -eu
repo="$(cd "$(dirname "$0")/.." && pwd)"
gateway_env="${GATEWAY_ENV:-$HOME/.fin-workbench-data/dev/gateway.env}"
if [ -f "$gateway_env" ]; then
    set -a
    . "$gateway_env"
    set +a
fi
if [ -z "${DATABASE_URL:-}" ]; then
    DATABASE_URL="postgresql://fw_app@127.0.0.1:${DB_PORT:-5500}/workbench"
    export DATABASE_URL
fi
cd "$repo"
exec uv run python -m backend.evals "$@"
