#!/bin/sh
# 第 3 课课前检查：金标抽好并预填、错例埋好、银标生成好、v1 提示词在、页面打得开。
#   make lesson-check N=03
#   API=http://127.0.0.1:8102 WEB=http://127.0.0.1:3102 make lesson-check N=03
set -u
API="${API:-http://127.0.0.1:8000}"
WEB="${WEB:-http://127.0.0.1:3000}"
SILVER_MIN="${SILVER_MIN:-150}"   # 日常那份银标至少要有这么多份
failed=0
check() {  # check <说明> <命令...>
    label="$1"; shift
    if "$@" >/dev/null 2>&1; then echo "  就绪  $label"; else echo "  缺    $label"; failed=1; fi
}
echo "第 3 课课前检查（后端 $API，网页 $WEB）"
check "后端在线，评测接口已挂上" sh -c "curl -fsS -m 5 '$API/health' | grep -q evals"
check "金标 20 份已抽好并全部预填（缺就跑 make lesson-03-prepare）" \
    sh -c "[ \"\$(curl -fsS -m 15 '$API/evals/gold' | python3 -c 'import json,sys; d=json.load(sys.stdin); print(sum(x[\"prefilled\"] for x in d[\"docs\"]))')\" = 20 ]"
check "金标还没开始核（已核的格数为 0）" sh -c "[ \"\$(curl -fsS -m 15 '$API/evals/gold' | python3 -c 'import json,sys; print(json.load(sys.stdin)[\"reviewed_cells\"])')\" = 0 ]"
check "错例已经埋好（缺就跑 make lesson-03-setup）" sh -c "curl -fsS -m 15 '$API/evals/gold' | python3 -c 'import json,sys; sys.exit(0 if json.load(sys.stdin)[\"traps_ready\"] else 1)'"
check "日常银标不少于 $SILVER_MIN 份（缺就接着跑 make lesson-03-prepare）" \
    sh -c "[ \"\$(curl -fsS -m 15 '$API/evals/silver' | python3 -c 'import json,sys; print(json.load(sys.stdin)[\"stats\"][\"daily\"])')\" -ge $SILVER_MIN ]"
check "留出的银标已分好" sh -c "[ \"\$(curl -fsS -m 15 '$API/evals/silver' | python3 -c 'import json,sys; print(json.load(sys.stdin)[\"stats\"][\"holdout\"])')\" -gt 0 ]"
check "学员第 2 课的提示词 v1 在" sh -c "curl -fsS -m 5 '$API/prompts/buyback_extract/v1' | grep -q body"
check "外置盘插着，金标原件读得出" sh -c "id=\$(curl -fsS -m 15 '$API/evals/gold' | python3 -c 'import json,sys; print(json.load(sys.stdin)[\"docs\"][0][\"announcement_id\"])'); curl -fsS -m 20 \"$API/announcements/\$id/pages\" | grep -q pages"
check "网页：金标核定" curl -fsS -m 15 "$WEB/evals/gold"
check "网页：银标和抽检" curl -fsS -m 15 "$WEB/evals/silver"
check "网页：成绩单" curl -fsS -m 15 "$WEB/evals/baseline"
check "提示卡" curl -fsS -m 5 "$WEB/lesson-cards/03"
if [ "$failed" -eq 0 ]; then echo "全部就绪。"; else echo "有缺项，先补齐再上课。"; fi
exit "$failed"
