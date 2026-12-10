#!/bin/sh
# 第 4 课课前检查：四种核查的那一批跑完了、评委偏差演示有结果、页面打得开。
#   make lesson-check N=04
#   API=http://127.0.0.1:8102 WEB=http://127.0.0.1:3102 make lesson-check N=04
set -u
API="${API:-http://127.0.0.1:8000}"
WEB="${WEB:-http://127.0.0.1:3000}"
failed=0
check() {  # check <说明> <命令...>
    label="$1"; shift
    if "$@" >/dev/null 2>&1; then echo "  就绪  $label"; else echo "  缺    $label"; failed=1; fi
}
ask() {  # ask <接口路径> <Python 表达式，d 是返回的 JSON，真就算就绪>
    curl -fsS -m 15 "$API$1" | python3 -c "import json,sys; d=json.load(sys.stdin); sys.exit(0 if ($2) else 1)"
}
echo "第 4 课课前检查（后端 $API，网页 $WEB）"
check "后端在线，评测接口已挂上" sh -c "curl -fsS -m 5 '$API/health' | grep -q evals"
check "四种核查跑完了一批（缺就跑 make lesson-04-prepare VERSION=v1）" \
    ask /evals/checks "d['batch'] and d['batch']['status'] == 'finished' and d['batch']['summary']['docs'] > 0"
check "这一批四种核查都有结果" \
    ask /evals/checks "all(c['tested'] > 0 for c in d['batch']['summary']['checks'].values())"
check "这一批还没人判过（对表从零开始）" ask /evals/reconcile "d['result']['human_cells'] == 0"
check "评委偏差演示有结果" ask /evals/checks "d['bias'] and d['bias']['status'] == 'finished'"
check "金标已经核完（评委偏差里的“实际对的比例”靠它）" ask /evals/gold "d['complete']"
check "评委提示词在" sh -c "curl -fsS -m 5 '$API/prompts/buyback_judge/ref' | grep -q body"
check "网页：四种自动核查" curl -fsS -m 15 "$WEB/evals/checks"
check "网页：错误分级清单" curl -fsS -m 15 "$WEB/evals/severity"
check "网页：对表" curl -fsS -m 15 "$WEB/evals/reconcile"
check "网页：待审池" curl -fsS -m 15 "$WEB/evals/pool"
check "提示卡" curl -fsS -m 5 "$WEB/lesson-cards/04"
if [ "$failed" -eq 0 ]; then echo "全部就绪。"; else echo "有缺项，先补齐再上课。"; fi
exit "$failed"
