"""网页上"对 / 错"按钮的统一落点。表只增；改主意就再点一次，汇总只算每个对象字段的最新判定。"""

from psycopg.types.json import Jsonb

from . import db

VERDICTS = ("right", "wrong")

INSERT = """
    INSERT INTO feedback (object_type, object_id, field, verdict, note, context, role_code, trace_id)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
    RETURNING id, object_type, object_id, field, verdict, note, context, role_code, created_at
"""
FILTER = """
    WHERE (%(object_type)s::text IS NULL OR object_type = %(object_type)s)
      AND (%(object_id)s::text IS NULL OR object_id = %(object_id)s)
      AND (%(field)s::text IS NULL OR field = %(field)s)
"""
ITEMS = f"""
    SELECT id, object_type, object_id, field, verdict, note, context, role_code, created_at
    FROM feedback {FILTER} ORDER BY id DESC LIMIT %(limit)s
"""
SUMMARY = f"""
    SELECT count(*) AS judged,
           count(*) FILTER (WHERE verdict = 'right') AS "right",
           count(*) FILTER (WHERE verdict = 'wrong') AS wrong,
           coalesce(sum(clicks), 0) AS clicks
    FROM (
        SELECT DISTINCT ON (object_type, object_id, field) verdict,
               count(*) OVER (PARTITION BY object_type, object_id, field) AS clicks
        FROM feedback {FILTER} ORDER BY object_type, object_id, field, id DESC
    ) latest
"""


def record(object_type, object_id, verdict, *, field="", note=None, context=None,
           role="research", trace_id=None, conn=None):
    """记一次判定，返回写入的那一行。verdict 取 right（对）或 wrong（错）。

    object_type 如 buyback_event_field、qa_answer、agent_step；field 是字段名，整体判定留空；
    context 放切片统计要用的东西（提示词版本、模型等）。
    """
    if verdict not in VERDICTS:
        raise ValueError("verdict 只能是 right 或 wrong")
    row = (object_type, str(object_id), field or "", verdict, note, Jsonb(context or {}), role,
           trace_id)
    if conn is not None:
        return conn.execute(INSERT, row).fetchone()
    with db.connect() as own:
        return own.execute(INSERT, row).fetchone()


def read(*, object_type=None, object_id=None, field=None, limit=100, conn=None):
    """返回最近的判定和汇总。采纳率 = 最新判定为"对"的对象字段数 / 判定过的对象字段数。"""
    values = {"object_type": object_type, "object_id": object_id, "field": field, "limit": limit}

    def run(c):
        return c.execute(ITEMS, values).fetchall(), c.execute(SUMMARY, values).fetchone()

    if conn is not None:
        items, summary = run(conn)
    else:
        with db.connect() as own:
            items, summary = run(own)
    judged = summary["judged"]
    summary["adoption_rate"] = round(summary["right"] / judged, 4) if judged else None
    return {"items": items, "summary": summary}
