"""告警：谁都可以发，网页顶栏挂红条，宿主机上的 scripts/notifier.py 弹系统通知。

alerts 表只增；确认另记在 alert_acks，一条告警最多确认一次。
"""

import psycopg

from . import db

LEVELS = ("info", "warning", "critical")
COLUMNS = """
    a.id, a.level, a.source, a.title, a.detail, a.dedup_key, a.created_at,
    k.acked_at, k.role_code AS acked_by, k.note AS ack_note
"""


def _run(conn, work):
    if conn is not None:
        return work(conn)
    with db.connect() as own:
        return work(own)


def fire(level, source, title, *, detail=None, dedup_key=None, conn=None):
    """发一条告警，返回这一行。level 取 info、warning、critical。

    给了 dedup_key 时，同一个 key 还有没确认的告警就不再新发，直接返回那一条，
    免得同一件事（如"今日花费到 80%"）反复刷屏。
    """
    if level not in LEVELS:
        raise ValueError("level 只能是 info、warning、critical")

    def work(c):
        if dedup_key:
            existing = c.execute(f"""
                SELECT {COLUMNS} FROM alerts a LEFT JOIN alert_acks k ON k.alert_id = a.id
                WHERE a.dedup_key = %s AND k.alert_id IS NULL ORDER BY a.id DESC LIMIT 1
            """, (dedup_key,)).fetchone()
            if existing:
                return {**existing, "created": False}
        row = c.execute("""
            INSERT INTO alerts (level, source, title, detail, dedup_key)
            VALUES (%s, %s, %s, %s, %s)
            RETURNING id, level, source, title, detail, dedup_key, created_at
        """, (level, source, title, detail, dedup_key)).fetchone()
        return {**row, "acked_at": None, "acked_by": None, "ack_note": None, "created": True}

    return _run(conn, work)


def read(*, active=False, after_id=0, limit=50, conn=None):
    """告警列表，新的在前。active=True 只要没确认的；after_id 只要编号更大的（轮询用）。"""
    condition = "a.id > %s" + (" AND k.alert_id IS NULL" if active else "")
    return _run(conn, lambda c: c.execute(f"""
        SELECT {COLUMNS} FROM alerts a LEFT JOIN alert_acks k ON k.alert_id = a.id
        WHERE {condition} ORDER BY a.id DESC LIMIT %s
    """, (after_id, limit)).fetchall())


def ack(alert_id, *, role="research", note=None, conn=None):
    """确认一条告警。不存在返回 None；已经确认过的原样返回，不重复记。"""

    def work(c):
        try:
            with c.transaction():
                c.execute("INSERT INTO alert_acks (alert_id, role_code, note) VALUES (%s, %s, %s)",
                          (alert_id, role, note))
        except psycopg.errors.UniqueViolation:
            pass
        except psycopg.errors.ForeignKeyViolation:
            return None
        return c.execute(f"""
            SELECT {COLUMNS} FROM alerts a LEFT JOIN alert_acks k ON k.alert_id = a.id
            WHERE a.id = %s
        """, (alert_id,)).fetchone()

    return _run(conn, work)
