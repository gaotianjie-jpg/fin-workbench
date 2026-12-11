"""从各次可用时点的唯一入口复原一轮回购，按独立的原件对照值核对回放读数。"""

from datetime import datetime, time, timedelta

from backend.common import effects
from backend.common.context import SHANGHAI

# 历史明细用 101 的全版本时点函数。每份公告取最新一次入库，保留同一可用时刻的不同公告。
# 当时生效的金额单独由 fn_get_buyback_as_of 选取，不能把抽取尝试数当成轮数。
RADAR_HISTORY = """
    WITH latest AS (
        SELECT DISTINCT ON (announcement_id) * FROM fn_buyback_events_as_of(app_as_of())
        WHERE security_code = %(security_code)s
        ORDER BY announcement_id, id DESC
    )
    SELECT e.*, e.id AS event_id, a.title, a.announced_at AS published_at, a.has_original
    FROM latest e JOIN lesson_announcements a USING (announcement_id)
    WHERE e.first_plan_date = %(plan)s
    ORDER BY a.announced_at, a.announcement_id
"""


def radar_history(conn, security_code, plan):
    return conn.execute(RADAR_HISTORY, {"security_code": security_code, "plan": plan}).fetchall()


# 先枚举这一轮实际发生变更的可见时刻，再逐个问唯一入口当时生效的版本。
# 同一时刻两份公告、多模型抽出不同预案日，都由数据库按自己的去重和排序规则决定。
HISTORY = """
    WITH moments AS (
        SELECT DISTINCT available_at FROM fn_buyback_events_as_of(app_as_of())
        WHERE security_code = %(security_code)s AND first_plan_date = %(plan)s
    )
    SELECT e.*, e.id AS event_id, a.title, a.announced_at AS published_at, a.has_original FROM moments
    CROSS JOIN LATERAL fn_get_buyback_as_of(moments.available_at) e
    JOIN lesson_announcements a USING (announcement_id)
    WHERE e.security_code = %(security_code)s AND e.first_plan_date = %(plan)s
    ORDER BY moments.available_at
"""


def history(conn, security_code, plan):
    return conn.execute(HISTORY, {"security_code": security_code, "plan": plan}).fetchall()


def close_on(day):
    return datetime.combine(day, time(15), SHANGHAI)


def dates(available):
    day = available.astimezone(SHANGHAI).date()
    return day - timedelta(days=1), day + timedelta(days=1)


def case_list(conn, selected_id=None):
    rows = conn.execute("""
        SELECT c.old_id AS case_id, c.security_code, o.security_name, c.first_plan_date,
               c.field,
               n.available_at
        FROM lesson_correction_cases c JOIN lesson_announcements o ON o.announcement_id = c.old_id
        JOIN lesson_announcements n ON n.announcement_id = c.new_id
        ORDER BY c.security_code, c.first_plan_date
    """).fetchall()
    for row in rows:
        moment = row.pop("available_at")
        row["before_date"], row["after_date"] = dates(moment) if moment else (None, None)
    if selected_id and not any(row["case_id"] == selected_id for row in rows):
        # 只按来访者本已知道的公告查其当时可见的轮次。未来是否更正不参与查询。
        selected = conn.execute("""
            SELECT a.announcement_id AS case_id, a.security_code, a.security_name, e.first_plan_date
            FROM lesson_announcements a
            CROSS JOIN LATERAL fn_get_buyback_as_of(least(a.available_at, app_as_of())) e
            WHERE a.announcement_id = %s AND e.announcement_id = a.announcement_id
              AND e.first_plan_date IS NOT NULL
        """, (selected_id,)).fetchone()
        if selected:
            rows.append({**selected, "field": None, "before_date": None, "after_date": None})
    return rows


def event_at(conn, code, plan, cutoff):
    return conn.execute("""
        SELECT announcement_id, amount_lower, amount_upper, price_cap, repurchased_amount
        FROM fn_get_buyback_as_of(least(%s, app_as_of()))
        WHERE security_code = %s AND first_plan_date = %s
    """, (cutoff, code, plan)).fetchone()


def score(conn, *, record=True):
    cases = conn.execute("""
        SELECT c.*, n.available_at, app_as_of() AS cutoff
        FROM lesson_correction_cases c
        JOIN lesson_announcements o ON o.announcement_id = c.old_id
        JOIN lesson_announcements n ON n.announcement_id = c.new_id
    """).fetchall()
    counts = {"before": 0, "after": 0}
    total = 0
    for case in cases:
        before, after = (close_on(day) for day in dates(case["available_at"]))
        if after > case["cutoff"]:
            continue
        total += 1
        for key, cutoff, prefix in [("before", before, "old"), ("after", after, "new")]:
            row = event_at(conn, case["security_code"], case["first_plan_date"], cutoff)
            if (row and row["announcement_id"] == case[f"{prefix}_id"]
                    and row[case["field"]] == case[f"{prefix}_value"]):
                counts[key] += 1
    result = {}
    for key, label in [("before", "更正前读对比例"), ("after", "更正后读对比例")]:
        right = counts[key]
        percent = round(right * 100 / total, 2) if total else None
        result[key] = {"right": right, "total": total, "percent": percent}
        if record and total:
            effects.record("pit", label, percent, unit="%", version="原件字段与编号", lesson=8,
                           sample_size=total, note=f"{right}/{total}", conn=conn)
    return result
