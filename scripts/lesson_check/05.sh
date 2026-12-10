#!/bin/sh
# 第 5 课课前检查：v1 已经在金标和银标上测过两遍（第二遍量波动）、错例分类看得到、对比页打得开。
#   make lesson-check N=05
#   API=http://127.0.0.1:8102 WEB=http://127.0.0.1:3102 make lesson-check N=05
set -u
API="${API:-http://127.0.0.1:8000}"
WEB="${WEB:-http://127.0.0.1:3000}"
BASE="${BASE:-v1}"
ROUTE="${ROUTE:-buyback}"
failed=0
check() {  # check <说明> <命令...>
    label="$1"; shift
    if "$@" >/dev/null 2>&1; then echo "  就绪  $label"; else echo "  缺    $label"; failed=1; fi
}
ask() {  # ask <接口路径> <Python 表达式，d 是返回的 JSON，真就算就绪>
    curl -fsS -m 20 "$API$1" | python3 -c "import json,sys; d=json.load(sys.stdin); sys.exit(0 if ($2) else 1)"
}
echo "第 5 课课前检查（后端 $API，网页 $WEB；改之前的版本 $BASE，路由 $ROUTE）"
check "后端在线，评测接口已挂上" sh -c "curl -fsS -m 5 '$API/health' | grep -q evals"
check "金标已经核完" ask /evals/gold "d['complete']"
check "$BASE 测过两遍，量得出两遍之间的波动（缺就跑 make lesson-05-prepare）" \
    ask "/evals/compare?base=$BASE&new=$BASE&route=$ROUTE" "not d['missing'] and d['noise'] is not None"
check "$BASE 的错例分类有内容" ask /evals/errors "d['card'] is not None and d['total'] > 0"
check "错误分级清单已经定过（第 4 课）" ask /evals/levels "d['version'] >= 1"
check "留出的银标还没被 v2 看过" ask /evals/silver "not any(v['prompt_version'] == 'v2' for v in d['holdout_views'])"
check "对比表贴评论的脚本在" test -x scripts/post_eval_compare.sh
check "网页：错例分类" curl -fsS -m 20 "$WEB/evals/errors"
check "网页：前后对比" curl -fsS -m 15 "$WEB/evals/compare"
check "网页：提示词编辑" curl -fsS -m 15 "$WEB/prompts/buyback_extract"
check "提示卡" curl -fsS -m 5 "$WEB/lesson-cards/05"
if [ "$failed" -eq 0 ]; then echo "全部就绪。"; else echo "有缺项，先补齐再上课。"; fi
exit "$failed"
