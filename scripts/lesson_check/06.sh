#!/bin/sh
# 第 6 课课前检查：选型已经跑完一次、网关配置里每条路由各写各的、换主力的命令能预演、页面打得开。
#   make lesson-check N=06
#   API=http://127.0.0.1:8102 WEB=http://127.0.0.1:3102 make lesson-check N=06
set -u
API="${API:-http://127.0.0.1:8000}"
WEB="${WEB:-http://127.0.0.1:3000}"
MIN_CANDIDATES="${MIN_CANDIDATES:-6}"
failed=0
check() {  # check <说明> <命令...>
    label="$1"; shift
    if "$@" >/dev/null 2>&1; then echo "  就绪  $label"; else echo "  缺    $label"; failed=1; fi
}
ask() {  # ask <接口路径> <Python 表达式，d 是返回的 JSON，真就算就绪>
    curl -fsS -m 20 "$API$1" | python3 -c "import json,sys; d=json.load(sys.stdin); sys.exit(0 if ($2) else 1)"
}
echo "第 6 课课前检查（后端 $API，网页 $WEB）"
check "后端在线，评测接口已挂上" sh -c "curl -fsS -m 5 '$API/health' | grep -q evals"
check "选型已经跑完一次（缺就跑 make lesson-06-prepare VERSION=v2）" \
    ask /evals/selection "d['selection'] and d['selection']['status'] == 'finished'"
check "跑完的候选不少于 $MIN_CANDIDATES 个，每个都有金标分" \
    ask /evals/selection "len([r for r in d['selection']['result']['rows'] if r['gold_f1'] is not None]) >= $MIN_CANDIDATES"
check "每个候选都量到了费用和首字延迟" \
    ask /evals/selection "all(r['cost_per_doc_usd'] is not None and r['ttft_ms_p50'] is not None for r in d['selection']['result']['rows'])"
check "网关配置里每条路由各写各的（没有共用的设置）" sh -c "! grep -v '^ *#' infra/litellm/config.yaml | grep -q '[&*][a-z_]'"
check "换主力的命令能预演" sh -c "make -s switch-main-model ROUTE=qwen-flash DRY=1 | grep -q 'model:'"
check "学员的提示词 v2 在" sh -c "curl -fsS -m 5 '$API/prompts/buyback_extract/v2' | grep -q body"
check "网页：选型对比" curl -fsS -m 15 "$WEB/evals/selection"
check "网页：成绩单" curl -fsS -m 15 "$WEB/evals/baseline"
check "提示卡" curl -fsS -m 5 "$WEB/lesson-cards/06"
if [ "$failed" -eq 0 ]; then echo "全部就绪。"; else echo "有缺项，先补齐再上课。"; fi
exit "$failed"
