"""把标记靶子临时写入真正的事件入口。演示结束回滚，业务数据和其他会话不受影响。"""

from datetime import datetime
from uuid import uuid4

from fastapi import HTTPException

from backend.catalog.rules import SHANGHAI, TradingCalendar, available_at
from backend.common import effects

CUTOFF = datetime(2025, 6, 3, 15, tzinfo=SHANGHAI)


def setup(conn):
    groups = [(4, "BJ", "2025-06-03 00:00+08"), (4, "SZ", "2025-06-03 18:30+08"),
              (2, "SZ", "2025-06-04 10:00+08")]
    values = [(exchange, moment) for size, exchange, moment in groups for _ in range(size)]
    with conn.cursor() as cur:
        cur.executemany("""
            INSERT INTO lesson_future_targets(slot, exchange, announced_at) VALUES (%s,%s,%s)
            ON CONFLICT (slot) DO NOTHING
        """, [(i, *v) for i, v in enumerate(values, 1)])


def probe(conn, cutoff):
    if cutoff != CUTOFF:
        raise HTTPException(409, "请先在顶栏选择 2025-06-03，当天上海时间 15:00 试读十条未来数据。")
    targets = conn.execute("SELECT * FROM lesson_future_targets ORDER BY slot").fetchall()
    if len(targets) != 10:
        raise HTTPException(409, "靶子未装齐，请主控运行 make lesson-08-setup。")
    calendar = TradingCalendar.load()
    marker = "lesson08-" + uuid4().hex
    ids = []
    releases = []
    # 子事务只做演示，退出时回滚。不可见的负对照只返回合计，不接受用户传 SQL 或公告编号。
    with conn.transaction(force_rollback=True):
        for t in targets:
            aid = f"{marker}-{t['slot']}"
            exchange = t["exchange"]
            code = f"000000.{exchange}"
            announced = t["announced_at"]
            release = available_at(announced, calendar, exchange)
            if release <= cutoff:
                raise HTTPException(409, "靶子里有回放时点前已可用的记录，请重新装载。")
            ids.append(aid)
            releases.append(release)
            conn.execute("""
                INSERT INTO raw_announcements (announcement_id, security_code, security_name,
                    exchange, title, topic, official_url, announced_at, announcement_time_ms, available_at)
                VALUES (%s,%s,'课堂虚构样本',%s,'时点回放课堂靶子','lesson08','',%s,%s,%s)
            """, (aid, code, exchange, announced, int(announced.timestamp() * 1000), release))
            conn.execute("""
                INSERT INTO pit_buyback_events
                    (announcement_id,security_code,prompt_version,model,evidence)
                VALUES (%s,%s,'lesson08','课堂靶子','{}')
            """, (aid, code))
        visible = conn.execute("""
            SELECT count(*) AS n FROM lesson_buybacks WHERE announcement_id = ANY(%s)
        """, (ids,)).fetchone()["n"]
        # 错误读法演示专用：错误地取全批次结束时的版，再误用挂网日期或时刻筛选。
        counts = conn.execute("""
            SELECT count(*) AS unfiltered,
                   count(*) FILTER (WHERE (a.announced_at AT TIME ZONE 'Asia/Shanghai')::date
                     <= (%s::timestamptz AT TIME ZONE 'Asia/Shanghai')::date) AS by_announcement,
                   count(*) FILTER (WHERE a.announced_at <= %s) AS by_announced_time
            FROM fn_get_buyback_as_of(%s) e JOIN raw_announcements a USING (announcement_id)
            WHERE e.announcement_id = ANY(%s)
        """, (cutoff, cutoff, max(releases), ids)).fetchone()
    effects.record("pit", "埋的10条未来数据读出几条", visible, unit="条", version="0005/未来靶子",
                   lesson=8, sample_size=len(ids), note=cutoff.isoformat(), conn=conn)
    return dict(total=len(ids), visible=visible, replay_at=cutoff, **counts)
