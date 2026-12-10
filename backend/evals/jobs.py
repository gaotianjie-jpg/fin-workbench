"""网页上点的"一键跑"在后台线程里跑，页面拿任务编号查进度。

任务本身不存运行结果以外的状态：批量运行都是可续跑的，后端重启把线程弄丢了，
页面上会显示"中断"，再点一次同样的按钮就从断的地方接着跑。
"""

import logging
import threading
import time

from psycopg.types.json import Jsonb

from backend.common import db, llm

log = logging.getLogger(__name__)
_alive = {}
_lock = threading.Lock()
STALE_SECONDS = 90


class Job:
    def __init__(self, job_id):
        self.id = job_id
        self._last = 0.0
        self._state = {}

    def progress(self, **values):
        """更新进度（页面上显示）。写库有节流，最后一次一定写。"""
        self._state.update(values)
        if time.monotonic() - self._last < 1.0 and not values.get("force"):
            return
        self._last = time.monotonic()
        try:
            with db.connect(autocommit=True) as conn:
                conn.execute("UPDATE eval_jobs SET progress = %s, heartbeat_at = clock_timestamp() WHERE id = %s",
                             (Jsonb({k: v for k, v in self._state.items() if k != "force"}), self.id))
        except Exception:
            log.warning("任务 %s 的进度没写进去", self.id, exc_info=True)

    def step(self, stage):
        """给批量运行器用的进度回调：stage 是这一段的名字。"""
        return lambda done, total, row=None: self.progress(stage=stage, done=done, total=total)


def _run(job, target):
    status, result, error = "finished", None, None
    try:
        result = target(job)
    except llm.LLMError as exc:
        status, error = "failed", exc.detail
    except Exception as exc:
        log.exception("后台任务 %s 出错", job.id)
        status, error = "failed", getattr(exc, "detail", None) or f"{type(exc).__name__}: {exc}"
    finally:
        with _lock:
            _alive.pop(job.id, None)
    with db.connect(autocommit=True) as conn:
        conn.execute("""
            UPDATE eval_jobs SET status = %s, result = %s, error = %s, finished_at = clock_timestamp(),
                   heartbeat_at = clock_timestamp() WHERE id = %s
        """, (status, Jsonb(_plain(result)) if result is not None else None, error and str(error)[:1000], job.id))


def _plain(value):
    """结果里的 Decimal、时间转成 JSON 能存的。"""
    from fastapi.encoders import jsonable_encoder
    return jsonable_encoder(value)


def start(kind, params, target):
    """起一个后台任务，返回任务编号。同一类任务还在跑就直接返回那一个，不重复起。"""
    with _lock:
        with db.connect(autocommit=True) as conn:
            running = conn.execute(
                "SELECT id FROM eval_jobs WHERE kind = %s AND status = 'running' ORDER BY id DESC", (kind,)
            ).fetchall()
            for row in running:
                if row["id"] in _alive:
                    return row["id"]
                conn.execute("UPDATE eval_jobs SET status = 'stopped', error = '后端重启，任务中断', "
                             "finished_at = clock_timestamp() WHERE id = %s", (row["id"],))
            job_id = conn.execute("INSERT INTO eval_jobs (kind, params) VALUES (%s, %s) RETURNING id",
                                  (kind, Jsonb(_plain(params)))).fetchone()["id"]
        job = Job(job_id)
        thread = threading.Thread(target=_run, args=(job, target), name=f"eval-job-{job_id}", daemon=True)
        _alive[job_id] = thread
        thread.start()
    return job_id


def read(job_id):
    with db.connect() as conn:
        row = conn.execute("SELECT *, clock_timestamp() - heartbeat_at AS quiet FROM eval_jobs WHERE id = %s",
                           (job_id,)).fetchone()
    return _shown(row)


def latest(kind):
    with db.connect() as conn:
        row = conn.execute("SELECT *, clock_timestamp() - heartbeat_at AS quiet FROM eval_jobs "
                           "WHERE kind = %s ORDER BY id DESC LIMIT 1", (kind,)).fetchone()
    return _shown(row)


def _shown(row):
    if row is None:
        return None
    quiet = row.pop("quiet").total_seconds()
    if row["status"] == "running" and row["id"] not in _alive and quiet > STALE_SECONDS:
        row = {**row, "status": "stopped", "error": "任务中断了（后端重启过）。再点一次就从断的地方接着跑。"}
    return row
