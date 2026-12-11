#!/bin/sh
# 第 2 课课前检查：字段字典、提示词写作台、事件雷达、抽查 10 份。全部就绪才返回 0。
#   make lesson-check N=02
#   API=http://127.0.0.1:8101 WEB=http://127.0.0.1:3101 make lesson-check N=02
set -u
API="${API:-http://127.0.0.1:8000}"
WEB="${WEB:-http://127.0.0.1:3000}"
failed=0
check() {  # check <说明> <命令...>
    label="$1"; shift
    if "$@" >/dev/null 2>&1; then echo "  就绪  $label"; else echo "  缺    $label"; failed=1; fi
}
echo "第 2 课课前检查（后端 $API，网页 $WEB）"
check "后端在线" curl -fsS -m 5 "$API/health"
check "字段字典的建议初稿在" sh -c "curl -fsS -m 5 '$API/buyback/dictionaries' | grep -q '\"suggested\"'"
check "备课的选项版提示词在（ref-options）" sh -c "curl -fsS -m 5 '$API/prompts/buyback_extract/ref-options' | grep -q body"
check "有已归档原件的回购公告可抽查" sh -c "curl -fsS -m 10 '$API/lab/random-announcement' | grep -q announcement_id"
check "事件雷达可查" sh -c "curl -fsS -m 15 '$API/buyback/radar?limit=1' | grep -q '\"total\"'"
check "雷达里已有抽好的事件（没有就先跑 make lesson-02-prepare）" sh -c "curl -fsS -m 15 '$API/buyback/radar?extracted=true&limit=1' | grep -q '\"event_id\":[0-9]'"
check "对错反馈可写可读" curl -fsS -m 5 "$API/feedback?object_type=buyback_run_field&limit=1"
check "原件盘在（能读一份原件的页文字）" sh -c "id=\$(curl -fsS -m 10 '$API/lab/random-announcement' | sed -n 's/.*\"announcement_id\":\"\\([^\"]*\\)\".*/\\1/p'); curl -fsS -m 30 \"$API/announcements/\$id/pages\" | grep -q '\"pages\"'"
check "网页：事件雷达" curl -fsS -m 20 "$WEB/events"
check "网页：字段字典" curl -fsS -m 20 "$WEB/events/dictionary"
check "网页：提示词写作台" curl -fsS -m 20 "$WEB/prompts/buyback_extract"
check "网页：抽查 10 份" curl -fsS -m 20 "$WEB/events/spot-check"
check "提示卡" curl -fsS -m 5 "$WEB/lesson-cards/02"
if [ "$failed" -eq 0 ]; then echo "全部就绪。"; else echo "有缺项，先补齐再上课。"; fi
exit "$failed"
