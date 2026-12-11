"""任务调用业务服务。最终告警先入本地持久卷，后端停机期间留待重送。"""

import hashlib
import json
import logging
import os
import time
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def post(path, body):
    url = os.environ["SCHEDULING_BACKEND_URL"].rstrip("/") + "/scheduling/internal/" + path
    request = Request(url, data=json.dumps(body).encode(), headers={
        "Content-Type": "application/json",
        "X-Scheduling-Token": os.environ["SCHEDULING_INTERNAL_TOKEN"],
    })
    try:
        with urlopen(request, timeout=15 if path == "failure" else 7200) as response:
            return json.load(response)
    except HTTPError as exc:
        try:
            detail = json.load(exc)["detail"]
        except (ValueError, KeyError, TypeError):
            detail = f"HTTP {exc.code}"
        raise RuntimeError(f"工作台执行失败：{str(detail)[:500]}") from None


def outbox():
    return Path(os.getenv("AIRFLOW_HOME", "/opt/airflow")) / "failure-outbox"


def deliver(path):
    # 两个投递者可能同时读到同一封。后端在同一事务内按运行编号和步骤去重。
    try:
        body = json.loads(path.read_text())
    except FileNotFoundError:
        return
    try:
        post("failure", body)
    except (OSError, RuntimeError, ValueError):
        logging.getLogger(__name__).warning("最终告警暂未送达，已保留在调度卷中")
        return
    path.unlink(missing_ok=True)


def enqueue(body):
    queue = outbox()
    queue.mkdir(mode=0o700, exist_ok=True)
    key = hashlib.sha256(json.dumps([body["run_id"], body["step"]]).encode()).hexdigest()
    path = queue / (key + ".json")
    with NamedTemporaryFile(dir=queue, mode="w", delete=False) as tmp:
        json.dump(body, tmp)
        tmp.flush()
        os.fsync(tmp.fileno())
    os.replace(tmp.name, path)
    directory_fd = os.open(queue, os.O_RDONLY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)
    deliver(path)


def flush():
    for path in outbox().glob("*.json"):
        try:
            deliver(path)
        except (OSError, ValueError):
            logging.getLogger(__name__).exception("读取待送告警失败，保留文件并继续投递其他告警")


if __name__ == "__main__":
    while True:
        flush()
        time.sleep(30)
