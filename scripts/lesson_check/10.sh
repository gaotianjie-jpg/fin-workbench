#!/bin/sh
# 首次运行前需在宿主机完成 lesson-10-setup 和 lesson-10-prepare。
set -eu
api=${API:-http://127.0.0.1:8105}
web=${WEB:-http://127.0.0.1:3105}
curl -fsS --max-time 15 "$api/scheduling/status" | python3 -c '
import json,sys
d=json.load(sys.stdin)
checks=[
    ("Airflow 能读取每日任务链", not d["airflow_error"]),
    ("已装载真实档案", bool(d["archive_days"])),
    ("两遍核对已登记", any(m["metric"]=="两遍结果一致的比例" for m in d["metrics"]))]
for label,ok in checks: print(("就绪　" if ok else "缺少　")+label)
sys.exit(not all(ok for _,ok in checks))'
curl -fsS --max-time 15 "$api/scheduling/readiness" >/dev/null
echo '就绪　任务链已启用，默认课堂样本的原件校验通过'
curl -fsS --max-time 20 "$web/ledger" | python3 -c '
from html.parser import HTMLParser
import sys
class Links(HTMLParser):
    found = False
    def handle_starttag(self, tag, attrs):
        if tag == "a" and dict(attrs).get("href") == "/ledger/scheduling":
            self.found = True
links = Links()
links.feed(sys.stdin.read())
if not links.found: sys.exit("缺少　账本页的调度标签，请从 web 目录启动网页")
print("就绪　账本页的调度标签")'
curl -fsS --max-time 20 "$web/ledger/scheduling" | python3 -c '
import sys
page=sys.stdin.read()
assert "仅此一次模拟断网" in page and "同日连跑两遍" in page, "调度页缺按钮"
print("就绪　网页调度动作")'
curl -fsS --max-time 15 "$web/api/scheduling/design" >/dev/null
curl -fsS --max-time 5 "$web/lesson-cards/10" >/dev/null
echo '就绪　设计导出和提示卡'
