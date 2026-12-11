"""解释并比较目录的时点规则。交易日判断与入库使用同一份日历。"""

from collections import defaultdict
from datetime import datetime, time

from backend.catalog.rules import MIDNIGHT_BEFORE_OPEN, SHANGHAI, TradingCalendar, available_at

VERSION = "0005_midnight_rule"
RULES = [
    "公告记录事件发生、挂网、入库、可用四个时间。没有披露的事件时间留空。",
    "有挂网时刻的公告，交易日 15:00 整及以前记当日 15:00；收盘后和休市日记下一交易日 09:15。",
    "零点表示来源只给了日期。沪深按当日 09:15，休市顺延；北交所和交易所待核实的记下一交易日 09:15。",
    "日行情在交易日 16:30 可用。预测登记必须严格晚于所依据事件的可用时间。",
    "同一证券、同一首次预案日归为一轮；缺首次预案日按公告编号单列。修订只新增，每个时点只读当时已可用的最新版。",
    "可用时间按来源公告现行规则读取，原始毫秒值和事件写入时的时间快照可供复核。",
]


def explanation(row, calendar):
    moment = row["announced_at"].astimezone(SHANGHAI)
    expected = available_at(moment, calendar, row["exchange"])
    if moment.time() == time.min:
        if row["exchange"] in MIDNIGHT_BEFORE_OPEN:
            reason = "沪深只给了日期，取当日 09:15" if calendar.trading_day(moment.date()) else "沪深只给了日期且当天休市，顺延到下一交易日 09:15"
        else:
            reason = "只给了日期，北交所或交易所待核实，按下一交易日 09:15"
    elif not calendar.trading_day(moment.date()):
        reason = "挂网当天休市，取下一交易日 09:15"
    elif moment.time() > time(15):
        reason = "交易日收盘后挂网，取下一交易日 09:15"
    else:
        reason = "交易日 15:00 整及以前挂网，取当天 15:00"
    if row["available_at"] != expected:
        reason += f"。目录登记值与现行规则不一致，按规则应为 {expected:%Y-%m-%d %H:%M}"
    return reason


def stats(conn, *, full_catalog=False):
    calendar = TradingCalendar.load()
    # 用来源原始毫秒归日，同交易所同日的零点记录只需比较一次。带时刻的规则没有变化。
    source_view = "raw_announcements" if full_catalog else "lesson_announcements"
    counts = conn.execute(f"""
        WITH source AS (
            SELECT exchange, to_timestamp(announcement_time_ms / 1000.0)
                    AT TIME ZONE 'Asia/Shanghai' AS local_time
            FROM {source_view}
        )
        SELECT exchange, local_time::date AS day, count(*) AS total,
               count(*) FILTER (WHERE local_time::time = time '00:00') AS midnight
        FROM source GROUP BY exchange, local_time::date
    """).fetchall()
    items = defaultdict(lambda: {"total": 0, "midnight": 0, "changed": 0})
    for row in counts:
        exchange = row["exchange"]
        dest = items[exchange or "待核实"]
        dest["total"] += row["total"]
        dest["midnight"] += row["midnight"]
        if row["midnight"]:
            midnight = datetime.combine(row["day"], time.min, SHANGHAI)
            if available_at(midnight, calendar, exchange) != available_at(midnight, calendar):
                dest["changed"] += row["midnight"]
    return {
        "items": [dict(exchange=k, **v) for k, v in sorted(items.items())],
        "total": sum(v["total"] for v in items.values()),
        "changed": sum(v["changed"] for v in items.values()),
    }
