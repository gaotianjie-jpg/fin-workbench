"""只在上第 10 课时运行。宿主机持有数据库凭证，工作台只交付三个固定动作。"""

import fcntl
import json
import os
import re
import time
from pathlib import Path

from .backup import ACTIONS, DrillError, _save, run_action

SPOOL = Path.home() / ".fin-workbench-data/lesson10-backup-requests"


def _consume(path):
    key = path.stem
    if not re.fullmatch("[0-9a-f]{32}", key):
        return
    active = path.with_suffix(".active")
    result = path.with_suffix(".result")
    path.rename(active)
    try:
        action = json.loads(active.read_text())["action"]
        if action not in ACTIONS:
            raise DrillError("未知的备份动作。")
        response = {"result": run_action(action)}
    except (OSError, ValueError, KeyError, TypeError, DrillError) as exc:
        response = {"error": str(exc) if isinstance(exc, DrillError) else "演练请求无效。"}
    (path.parent / "worker.ready").touch()
    _save(result, response, mode=0o644)
    active.unlink()


def serve(directory):
    if os.getenv("FW_BACKUP_SPOOL"):
        raise DrillError("宿主机服务请移除 FW_BACKUP_SPOOL。")
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    with (directory / "worker.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise DrillError("备份演练服务已经启动。") from None
        # 上次进程退出时已开始的操作只报告中断，由使用者选择重试。
        for path in directory.glob("*.active"):
            result = path.with_suffix(".result")
            if not result.exists():
                _save(result, {"error": "宿主机进程中断，请重新执行这个动作。"}, mode=0o644)
            path.unlink()
        print("已就绪，等待第 10 课备份、恢复或清理请求。", flush=True)
        ready = directory / "worker.ready"
        try:
            while True:
                ready.touch()
                for path in sorted(directory.glob("*.request")):
                    if time.time() - path.stat().st_mtime > 3600:
                        path.unlink()
                        continue
                    _consume(path)
                time.sleep(0.5)
        finally:
            ready.unlink(missing_ok=True)


if __name__ == "__main__":
    try:
        serve(Path(os.environ.get("FW_BACKUP_HOST_SPOOL", SPOOL)))
    except KeyboardInterrupt:
        pass
