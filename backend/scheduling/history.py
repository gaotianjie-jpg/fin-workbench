"""保存实际执行过的步骤及课堂动作。每次尝试独立计时。"""

import logging
from time import monotonic

from psycopg.types.json import Jsonb

from backend.common import alerts, db

LOG = logging.getLogger(__name__)
LOG_COLUMNS = """id, run_id, day, step, attempt, mode, slot, state, message, result,
                 elapsed_ms, recorded_at"""


def append(conn, item, state, message="", *, elapsed=None, result=None):
    return conn.execute("""
        INSERT INTO scheduling_history(run_id,day,step,attempt,mode,slot,state,message,elapsed_ms,result)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id
    """, (item.run_id, item.day, item.step, item.attempt, item.mode, item.slot, state, message,
          elapsed, Jsonb(result or {}))).fetchone()


def execute(item, function, *, known_errors=()):
    """同一个 HTTP 尝试重复送达时复用完成记录，避免再次调用业务命令。"""
    with db.connect(autocommit=True) as conn:
        key = f"lesson10:{item.run_id}:{item.step}:{item.attempt}"
        conn.execute("SELECT pg_advisory_lock(hashtextextended(%s, 10))", (key,))
        previous = conn.execute("""
            SELECT state,message,result FROM scheduling_history WHERE run_id=%s AND step=%s
            AND attempt=%s AND state IN ('success','skipped','failed') ORDER BY id DESC LIMIT 1
        """, (item.run_id, item.step, item.attempt)).fetchone()
        if previous:
            if previous["state"] == "failed":
                raise RuntimeError(previous["message"])
            return previous["result"]
        append(conn, item, "running", "开始执行")
        start = monotonic()
        try:
            result = function()
        except Exception as exc:  # noqa: BLE001 -- 每个尝试都必须留下终态，网页仅显示已知类型的消息。
            # 连接串、第三方日志和任意命令参数不经由网页透传。
            message = str(exc) if isinstance(exc, known_errors) else f"执行失败（{type(exc).__name__}）"
            append(conn, item, "failed", message[:1500], elapsed=round((monotonic() - start) * 1000))
            LOG.warning("运行 %s 的步骤 %s 失败：%s", item.run_id, item.step, type(exc).__name__)
            raise RuntimeError(message[:1500]) from None
        append(conn, item, result.get("status", "success"), result.get("message", "已完成"),
               elapsed=round((monotonic() - start) * 1000), result=result)
        return result


def final_alert(conn, item):
    key = f"scheduling:{item.run_id}:{item.step}"
    row = conn.execute("""
        SELECT message FROM scheduling_history WHERE run_id=%s AND step=%s AND state='failed'
        ORDER BY id DESC LIMIT 1
    """, (item.run_id, item.step)).fetchone()
    reason = row["message"] if row else "任务执行进程报告失败，详见 Airflow 日志"
    from .schema import LABELS

    description = f"{reason.rstrip('。')}。在调度页选择 {item.day}，点“补跑选定日期”。"
    # 两笔记录同事务提交。重送的终态即使在告警已确认后到达，也不会再次打扰学员。
    if not append(conn, item, "alert", description):
        return
    alerts.fire("critical", "scheduling", f"{item.day} {LABELS[item.step]}最终失败",
                detail=description, dedup_key=key, conn=conn)


def recent_logs(conn):
    return conn.execute(f"""
        WITH recent AS (
            SELECT run_id FROM scheduling_history GROUP BY run_id ORDER BY max(id) DESC LIMIT 24
        )
        SELECT {LOG_COLUMNS} FROM scheduling_history JOIN recent USING(run_id) ORDER BY id DESC
    """).fetchall()
