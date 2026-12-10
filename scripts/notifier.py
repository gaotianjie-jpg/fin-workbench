#!/usr/bin/env python3
"""跑在宿主机上的告警通知器：隔一会儿问一次后端有没有新的未确认告警，有就弹 Mac 系统通知。

    python3 scripts/notifier.py                      # 默认问 http://127.0.0.1:8000，每 30 秒一次
    python3 scripts/notifier.py --backend http://127.0.0.1:8100 --interval 10
    python3 scripts/notifier.py --once --dry-run     # 只问一次，打印出来不弹窗

只用标准库。启动时已有的未确认告警也会弹一次（--skip-existing 可跳过）。
"""

import argparse
import json
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.request import urlopen

LEVELS = {"info": "提示", "warning": "警告", "critical": "严重"}
# 标题和正文走参数传给 AppleScript，不拼进脚本文本，告警内容里的引号不会被当成代码。
SCRIPT = (
    "on run argv",
    "display notification (item 2 of argv) with title (item 1 of argv) subtitle (item 3 of argv)",
    "end run",
)


def fetch(backend, after_id, timeout=5):
    url = f"{backend.rstrip('/')}/alerts?active=1&after_id={int(after_id)}&limit=50"
    with urlopen(url, timeout=timeout) as response:
        return json.load(response)["items"]


def notify(alert):
    title = f"工作台告警 · {LEVELS.get(alert['level'], alert['level'])}"
    body = (alert.get("detail") or alert["title"])[:200]
    command = ["osascript"]
    for line in SCRIPT:
        command += ["-e", line]
    subprocess.run([*command, title, body, f"{alert['title']}（{alert['source']}）"],
                   check=False, timeout=10)


def poll(backend, last_id, send=notify, read=fetch):
    """问一次，把编号大于 last_id 的告警按从旧到新弹出，返回新的 last_id。"""
    for alert in sorted(read(backend, last_id), key=lambda item: item["id"]):
        send(alert)
        last_id = max(last_id, alert["id"])
    return last_id


def main():
    parser = argparse.ArgumentParser(description="有新告警就弹 Mac 系统通知。")
    parser.add_argument("--backend", default="http://127.0.0.1:8000")
    parser.add_argument("--interval", type=float, default=30.0, help="隔多少秒问一次")
    parser.add_argument("--once", action="store_true", help="只问一次就退出")
    parser.add_argument("--dry-run", action="store_true", help="打印出来，不弹通知")
    parser.add_argument("--skip-existing", action="store_true", help="启动时已有的告警不弹")
    options = parser.parse_args()

    def show(alert):
        print(f"[{alert['level']}] #{alert['id']} {alert['title']}（{alert['source']}）", flush=True)
        if not options.dry_run:
            notify(alert)

    last_id = 0
    if options.skip_existing:
        try:
            last_id = max((item["id"] for item in fetch(options.backend, 0)), default=0)
        except (URLError, OSError, ValueError, KeyError):
            pass
    while True:
        try:
            last_id = poll(options.backend, last_id, send=show)
        except (URLError, OSError, ValueError, KeyError) as error:
            # 后端重启或暂时连不上是常事，下一轮再问。
            print(f"问不到后端：{error}", file=sys.stderr, flush=True)
        if options.once:
            return
        time.sleep(options.interval)


if __name__ == "__main__":
    main()
