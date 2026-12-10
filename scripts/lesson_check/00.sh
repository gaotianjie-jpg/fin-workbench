#!/bin/sh
# 第 0 课课前检查（也是别的课照着写的样子）：逐项检查，缺什么说什么，全部就绪才返回 0。
#   make lesson-check N=00            检查正式环境（后端 8000、网页 3000）
#   API=http://127.0.0.1:8100 WEB=http://127.0.0.1:3100 make lesson-check N=00
set -u
API="${API:-http://127.0.0.1:8000}"
WEB="${WEB:-http://127.0.0.1:3000}"
failed=0
check() {  # check <说明> <命令...>
    label="$1"; shift
    if "$@" >/dev/null 2>&1; then echo "  就绪  $label"; else echo "  缺    $label"; failed=1; fi
}
echo "第 0 课课前检查（后端 $API，网页 $WEB）"
check "后端在线" curl -fsS -m 5 "$API/health"
check "数据库可达" curl -fsS -m 5 "$API/health/db"
check "公告目录有数据" sh -c "curl -fsS -m 10 '$API/announcements?limit=1' | grep -q announcement_id"
check "有已归档原件的回购公告" sh -c "curl -fsS -m 10 '$API/announcements?limit=1&topic=share_buyback&has_original=true' | grep -q announcement_id"
check "参考版提示词在" sh -c "curl -fsS -m 5 '$API/prompts/buyback_extract/ref' | grep -q body"
check "效果数字接口可读" curl -fsS -m 5 "$API/effects"
check "网页首页" curl -fsS -m 10 "$WEB/"
check "网页到后端的转发" curl -fsS -m 10 "$WEB/api/health"
check "提示卡" curl -fsS -m 5 "$WEB/lesson-cards/00"
if [ "$failed" -eq 0 ]; then echo "全部就绪。"; else echo "有缺项，先补齐再上课。"; fi
exit "$failed"
