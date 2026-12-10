#!/usr/bin/env python3
"""跑在宿主机上的告警通知器：隔一会儿问一次后端有没有新的未确认告警，有就弹 Mac 系统通知。

    python3 scripts/notifier.py                      # 默认问 http://127.0.0.1:8000，每 30 秒一次
    python3 scripts/notifier.py --backend http://127.0.0.1:8100 --interval 10
    python3 scripts/notifier.py --once --dry-run     # 只问一次，打印出来不弹窗

只用标准库。启动时已有的未确认告警也会弹一次（--skip-existing 可跳过）。
"""

import argparse
import json
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from functools import cache
from pathlib import Path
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
                   check=True, timeout=10)


@cache
def _process_state():
    return sqlite3.connect(":memory:")


def poll(backend, last_id, send=notify, read=fetch, *, state=None):
    """升序扫描全部未确认告警，逐条发送并登记，返回至今见到的最大编号。

    state 可传通知器自己的 SQLite 连接以跨重启去重，省略时在当前进程内去重。
    """
    if state is None:
        state = _process_state()
    state.execute("""CREATE TABLE IF NOT EXISTS delivered (
        backend TEXT NOT NULL, alert_id INTEGER NOT NULL, PRIMARY KEY (backend, alert_id)
    ) WITHOUT ROWID""")
    cursor = 0
    while True:
        page = sorted(read(backend, cursor), key=lambda item: item["id"])
        if not page:
            return last_id
        for alert in page:
            cursor = alert["id"]
            last_id = max(last_id, cursor)
            with state:
                # 先占住此编号。发送成功才提交，异常时回滚，下一轮可补发。
                inserted = state.execute("INSERT OR IGNORE INTO delivered VALUES (?, ?)",
                                         (backend.rstrip("/"), cursor))
                if inserted.rowcount:
                    send(alert)


def main():
    parser = argparse.ArgumentParser(description="有新告警就弹 Mac 系统通知。")
    parser.add_argument("--backend", default="http://127.0.0.1:8000")
    parser.add_argument("--interval", type=float, default=30.0, help="隔多少秒问一次")
    parser.add_argument("--once", action="store_true", help="只问一次就退出")
    parser.add_argument("--dry-run", action="store_true", help="打印出来，不弹通知")
    parser.add_argument("--skip-existing", action="store_true", help="启动时已有的告警不弹")
    parser.add_argument("--state-file", type=Path,
                        default=Path.home() / ".fin-workbench-data/notifier.sqlite",
                        help="已发送告警编号的 SQLite 文件")
    options = parser.parse_args()

    def show(alert):
        print(f"[{alert['level']}] #{alert['id']} {alert['title']}（{alert['source']}）", flush=True)
        if not options.dry_run:
            notify(alert)

    if not options.dry_run:
        options.state_file.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(":memory:" if options.dry_run else options.state_file)) as state:
        last_id = 0
        skip = options.skip_existing
        while True:
            try:
                last_id = poll(options.backend, last_id, send=(lambda alert: None) if skip else show,
                               state=state)
                skip = False
            except (URLError, OSError, ValueError, KeyError, sqlite3.Error,
                    subprocess.SubprocessError) as error:
                print(f"告警通知未完成：{error}", file=sys.stderr, flush=True)
            if options.once:
                return
            time.sleep(options.interval)


if __name__ == "__main__":
    main()
