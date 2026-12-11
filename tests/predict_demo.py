"""第 11、12 课的回滚事务样本。只从测试和开发验收脚本导入。"""

from datetime import date, datetime, time, timedelta
from math import cos, sin

from psycopg.types.json import Jsonb

from backend.catalog.rules import SHANGHAI, TradingCalendar, available_at


def load_demo(conn, *, days=240):
    """调用方用建表账号开启事务并负责回滚。股票、公告和价格都为虚构。"""
    calendar = TradingCalendar.load()
    trading_days = []
    day = date(2024, 1, 2)
    while len(trading_days) < days:
        if calendar.trading_day(day):
            trading_days.append(day)
        day += timedelta(days=1)
    quotes, announcements, events = [], [], []
    for company in range(4):
        code = f"69990{company}.SH"
        name = f"虚构样本{['甲','乙','丙','丁'][company]}公司"
        for index, day in enumerate(trading_days):
            price = 55 + company + index * .012 + 3.1 * sin(index * .085 + company)
            price += 1.1 * cos(index * .38 + company)
            quotes.append((code, day, round(price, 4), 10_000 + (index * 77) % 2931,
                           "演练行业", round(100 + index * .036 + sin(index / 13), 4)))
            if index < 21 or index > days - 22 or (index - company) % 3:
                continue
            key = f"demo06-{company}-{index:03}"
            title = name + ["关于回购股份方案的公告", "股份回购进展公告",
                            "关于首次回购公司股份的公告"][(index // 3 + company) % 3]
            clock = time(0) if index % 2 == 0 else time(12)
            announced = datetime.combine(day, clock, SHANGHAI)
            announcements.append((key, code, name, title, int(announced.timestamp() * 1000),
                                  announced, available_at(announced, calendar, "SH")))
            events.append((key, code, day, "预案", 10_000 + index, 100_000 + index))
    with conn.cursor() as cursor:
        cursor.executemany("""
            INSERT INTO pit_daily_market (security_code,trade_date,adjusted_close,turnover,
                sw_level1_industry,industry_index_level) VALUES (%s,%s,%s,%s,%s,%s)
        """, quotes)
        cursor.executemany("""
            INSERT INTO raw_announcements (announcement_id,security_code,security_name,title,
                announcement_time_ms,announced_at,available_at,exchange,topic,official_url)
            VALUES (%s,%s,%s,%s,%s,%s,%s,'SH','share_buyback','urn:demo:06')
        """, announcements)
        cursor.executemany("""
            INSERT INTO pit_buyback_events (announcement_id,security_code,first_plan_date,stage,
                amount_lower,amount_upper,prompt_version,model,evidence)
            VALUES (%s,%s,%s,%s,%s,%s,'演练','虚构抽取','{}')
        """, events)
    return {"events": len(events), "market": len(quotes), "trading_days": days}


def seed_demo_judgments(conn):
    """为已完成回放的虚构证券生成可复算的两种教学回答，绝不调用真网关。"""
    rows = conn.execute("""
        SELECT DISTINCT ON (p.announcement_id) p.announcement_id,p.available_at,p.outcome,p.run_id
        FROM predict_replay_predictions p JOIN predict_runs r ON r.id=p.run_id
        WHERE p.announcement_id LIKE 'demo06-%' AND r.config->>'pool' = 'demo' AND r.config->>'feature_set'='title'
          AND p.horizon_days=20 AND p.segment='tune'
        ORDER BY p.announcement_id, p.run_id DESC
    """).fetchall()
    if rows and not conn.execute(
        "SELECT id FROM predict_runs WHERE kind='memory_sample' AND label='demo-memory-v1'"
    ).fetchone():
        config = {"replay_run_id": rows[0]["run_id"], "settings": {
            "pool": "demo", "feature_set": "title", "limit": len(rows), "route": "演练",
            "cutoff": None, "smoke": False}, "sample": [r["announcement_id"] for r in rows]}
        conn.execute("INSERT INTO predict_runs(kind,label,config) VALUES ('memory_sample','demo-memory-v1',%s)",
                     (Jsonb(config),))
    values = []
    for index, row in enumerate(rows):
        for variant, divisor in (("named", 3), ("masked", 2)):
            judgment = (index % divisor != 0) ^ (index % 5 == 0)
            values.append((row["announcement_id"], variant, int(judgment), row["outcome"],
                           row["available_at"]))
    with conn.cursor() as cursor:
        cursor.executemany("""
            INSERT INTO predict_llm_judgments (batch,announcement_id,variant,route,model,
                horizon_days,judgment,outcome,available_at)
            VALUES ('demo-memory-v1',%s,%s,'演练','虚构教学替身',20,%s,%s,%s)
            ON CONFLICT DO NOTHING
        """, values)
    return {"events": len(rows), "answers": len(values), "batch": "demo-memory-v1"}
