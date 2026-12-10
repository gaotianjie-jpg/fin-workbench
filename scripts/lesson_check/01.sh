#!/bin/sh
# 第 1 课课前检查：网关管理、调用实验、成本测算、追踪。全部就绪才返回 0。
#   make lesson-check N=01
#   API=http://127.0.0.1:8101 WEB=http://127.0.0.1:3101 PHOENIX=http://127.0.0.1:6101 make lesson-check N=01
set -u
API="${API:-http://127.0.0.1:8000}"
WEB="${WEB:-http://127.0.0.1:3000}"
PHOENIX="${PHOENIX:-http://127.0.0.1:6006}"
failed=0
check() {  # check <说明> <命令...>
    label="$1"; shift
    if "$@" >/dev/null 2>&1; then echo "  就绪  $label"; else echo "  缺    $label"; failed=1; fi
}
echo "第 1 课课前检查（后端 $API，网页 $WEB，追踪 $PHOENIX）"
check "后端在线，网关和实验的接口已挂上" sh -c "curl -fsS -m 5 '$API/health' | grep -q '\"gateway\"' && curl -fsS -m 5 '$API/health' | grep -q '\"lab\"'"
check "有已归档原件的回购公告" sh -c "curl -fsS -m 10 '$API/lab/random-announcement' | grep -q announcement_id"
check "参考版提示词在（学员的 v1 第 2 课才写）" sh -c "curl -fsS -m 5 '$API/prompts/buyback_extract/ref' | grep -q body"
check "查得到后端在用的那把虚拟密钥" sh -c "curl -fsS -m 12 '$API/gateway/keys' | grep -q '\"is_app\":true'"
check "后端配了网关管理密钥，网页上能改预算和限流" sh -c "curl -fsS -m 12 '$API/gateway/keys' | grep -q '\"can_manage\":true'"
check "单价表可读" sh -c "curl -fsS -m 5 '$API/lab/pricing' | grep -q usd_cny"
check "今日花费可读" curl -fsS -m 5 "$API/spend/today"
check "Phoenix 不用登录就能看（PHOENIX_ENABLE_AUTH=false）" curl -fsS -m 5 "$PHOENIX/v1/projects"
check "Phoenix 里已有网关送来的调用（项目 fin-workbench）" sh -c "curl -fsS -m 5 '$PHOENIX/v1/projects' | grep -q fin-workbench"
check "网页：单次调用实验" curl -fsS -m 20 "$WEB/ledger/lab"
check "网页：网关" curl -fsS -m 20 "$WEB/ledger/gateway"
check "网页：成本测算" curl -fsS -m 20 "$WEB/ledger/cost"
check "提示卡" curl -fsS -m 5 "$WEB/lesson-cards/01"
if [ "$failed" -eq 0 ]; then echo "全部就绪。再跑一次 make lesson-01-prepare，确认真调模型走得通。"; else echo "有缺项，先补齐再上课。"; fi
exit "$failed"
