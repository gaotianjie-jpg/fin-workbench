#!/bin/sh
# 开发用的假网关：照仓库里的网关配置起一个 LiteLLM，所有路由都回假响应，不需要真密钥、不花钱。
# 用来测"换主力模型只改配置"这类只关心路由指到哪的事。
#   scripts/dev_mock_gateway.sh up <名字> <端口>           如 up 02 4102，容器叫 fwdev-02-litellm
#   scripts/dev_mock_gateway.sh ask <名字> <端口> <路由>    发一句话，打印网关实际转给了哪个型号
#   scripts/dev_mock_gateway.sh down <名字>
# 配置副本在 ~/.fin-workbench-data/dev/fwdev-<名字>-litellm.yaml，换主力的命令改的是这份副本：
#   make switch-main-model ROUTE=qwen-flash GATEWAY_CONFIG=<副本> GATEWAY_CONTAINER=fwdev-<名字>-litellm \
#        GATEWAY_URL=http://127.0.0.1:<端口>
set -eu
cmd="${1:?用法见文件头}"
tag="${2:?缺名字}"
name="fwdev-$tag-litellm"
repo="$(cd "$(dirname "$0")/.." && pwd)"
copy="$HOME/.fin-workbench-data/dev/$name.yaml"
key="sk-dev-$tag-mock"
image="ghcr.io/berriai/litellm:v1.108.27-lts"
case "$cmd" in
up)
    port="${3:?缺端口}"
    mkdir -p "$(dirname "$copy")"
    # 每条路由加一行假响应；去掉数据库和追踪，假网关不需要。
    awk '
        /^general_settings:/ { skip = 1 }
        skip { next }
        { print }
        /^ +api_key:/ { print "      mock_response: \"这是假网关的假响应\"" }
    ' "$repo/infra/litellm/config.yaml" > "$copy"
    printf 'general_settings:\n  master_key: %s\n' "$key" >> "$copy"
    docker rm -f "$name" >/dev/null 2>&1 || true
    docker run -d --name "$name" -p "127.0.0.1:$port:4000" \
        -e DASHSCOPE_API_KEY=fake -v "$copy:/config/litellm.yaml:ro" "$image" \
        --config /config/litellm.yaml --port 4000 >/dev/null
    tries=0
    until curl -fsS -m 3 "http://127.0.0.1:$port/health/liveliness" >/dev/null 2>&1; do
        tries=$((tries + 1))
        if [ "$tries" -gt 60 ]; then echo "假网关 60 秒没起来：docker logs $name"; exit 1; fi
        sleep 1
    done
    echo "假网关 $name 起在 http://127.0.0.1:$port ，配置副本 $copy"
    ;;
ask)
    port="${3:?缺端口}"
    route="${4:?缺路由}"
    curl -fsS -m 20 -D - -o /dev/null "http://127.0.0.1:$port/v1/chat/completions" \
        -H "Authorization: Bearer $key" -H 'Content-Type: application/json' \
        -d "{\"model\": \"$route\", \"messages\": [{\"role\": \"user\", \"content\": \"你好\"}]}" |
        tr -d '\r' | awk -v route="$route" 'tolower($1) == "x-litellm-model-name:" { print route " 实际转给了 " $2 }'
    ;;
down)
    docker rm -f "$name" >/dev/null && echo "已删除 $name"
    ;;
*)
    echo "未知命令 $cmd"
    exit 2
    ;;
esac
