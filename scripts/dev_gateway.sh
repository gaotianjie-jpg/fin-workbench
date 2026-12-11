#!/bin/sh
# 开发用的假网关（LiteLLM，回固定的假回答，不连百炼）：测预算、限流和管理接口用。
#   scripts/dev_gateway.sh up <名字> <端口> <数据库端口> [追踪地址]
#        起网关，连 dev_db.sh 起的库里的 litellm 库；给了追踪地址（如 http://host.docker.internal:6101）
#        就把每次调用送进那个 Phoenix
#   scripts/dev_gateway.sh key <名字> <端口>               发一把应用用的虚拟密钥，写进密钥文件
#   scripts/dev_gateway.sh down <名字>                     删掉
# 管理密钥和虚拟密钥放在仓库外：~/.fin-workbench-data/dev/<名字>-gateway.env，不打印。
#   set -a; . ~/.fin-workbench-data/dev/01-gateway.env; set +a
# 得到 LITELLM_BASE_URL、LITELLM_MASTER_KEY、LITELLM_API_KEY，供 make dev-backend GATEWAY_ENV=... 用。
set -eu
cmd="${1:?用法见文件头}"; short="${2:?缺名字}"; name="fwdev-$short-litellm"
repo="$(cd "$(dirname "$0")/.." && pwd)"
env_file="$HOME/.fin-workbench-data/dev/$short-gateway.env"
case "$cmd" in
up)
    port="${3:?缺端口}"; db_port="${4:?缺数据库端口}"; phoenix="${5:-}"
    otel=""
    if [ -n "$phoenix" ]; then
        otel="-e PHOENIX_COLLECTOR_HTTP_ENDPOINT=$phoenix/v1/traces -e PHOENIX_PROJECT_NAME=fin-workbench"
    fi
    mkdir -p "$(dirname "$env_file")"
    # 已有密钥文件就沿用里面的管理密钥（库里发过的虚拟密钥还认它），没有才新造。
    master="$(sed -n 's/^LITELLM_MASTER_KEY=//p' "$env_file" 2>/dev/null || true)"
    if [ -z "$master" ]; then
        master="sk-dev-$(openssl rand -hex 16)"
        ( umask 077; printf 'LITELLM_BASE_URL=http://127.0.0.1:%s/v1\nLITELLM_MASTER_KEY=%s\n' "$port" "$master" > "$env_file" )
    fi
    docker rm -f "$name" >/dev/null 2>&1 || true
    docker run -d --name "$name" -p "127.0.0.1:$port:4000" \
        -e DATABASE_URL="postgresql://fw_gateway@host.docker.internal:$db_port/litellm" \
        -e LITELLM_MASTER_KEY="$master" $otel \
        -v "$repo/infra/litellm/dev-mock.yaml:/config/litellm.yaml:ro" \
        ghcr.io/berriai/litellm:v1.108.27-lts --config /config/litellm.yaml --port 4000 >/dev/null
    printf '等网关起来'
    until curl -fsS -m 2 "http://127.0.0.1:$port/health/liveliness" >/dev/null 2>&1; do printf '.'; sleep 2; done
    echo " 好了：http://127.0.0.1:$port，密钥在 $env_file"
    ;;
key)
    port="${3:?缺端口}"
    . "$env_file"
    curl -sS -m 10 -o /dev/null "http://127.0.0.1:$port/key/delete" -H "Authorization: Bearer $LITELLM_MASTER_KEY" \
        -H 'Content-Type: application/json' -d '{"key_aliases": ["fin-workbench-app"]}' || true
    key="$(curl -fsS -m 10 "http://127.0.0.1:$port/key/generate" -H "Authorization: Bearer $LITELLM_MASTER_KEY" \
        -H 'Content-Type: application/json' -d '{"key_alias": "fin-workbench-app"}' |
        python3 -c 'import json,sys; print(json.load(sys.stdin)["key"])')"
    grep -v '^LITELLM_API_KEY=' "$env_file" > "$env_file.tmp" || true
    ( umask 077; cat "$env_file.tmp" > "$env_file"; printf 'LITELLM_API_KEY=%s\n' "$key" >> "$env_file" )
    rm -f "$env_file.tmp"
    echo "已发一把应用密钥（别名 fin-workbench-app），写进 $env_file"
    ;;
down) docker rm -f "$name" >/dev/null && echo "已删除 $name" ;;
*) echo "未知命令 $cmd"; exit 2 ;;
esac
