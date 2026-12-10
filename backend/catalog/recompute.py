"""从原始毫秒时间戳重算公告可用时间。扫描与更新使用同一数据库事务。"""

import logging
import os

from .rules import TradingCalendar, announced_time, available_at


def recompute(conn, calendar: TradingCalendar) -> tuple[int, int]:
    scanned = changed = 0
    with conn.transaction(), conn.cursor(name="raw_availability_scan") as source:
        # 同一时刻只执行一轮重算，目录分页入库和只读查询仍可继续。
        conn.execute("SELECT pg_advisory_xact_lock(74691, 2)")
        source.execute(
            "SELECT announcement_id, announcement_time_ms, available_at, exchange FROM raw_announcements")
        while rows := source.fetchmany(1000):
            scanned += len(rows)
            ids, times = [], []
            for announcement_id, milliseconds, previous, exchange in rows:
                try:
                    current = available_at(announced_time(milliseconds), calendar, exchange)
                except (OverflowError, ValueError) as exc:
                    raise ValueError(f"公告 {announcement_id} 无法重算：{exc}") from exc
                if current != previous:
                    ids.append(announcement_id)
                    times.append(current)
            if ids:
                result = conn.execute("""
                    UPDATE raw_announcements a SET available_at = v.available_at
                    FROM unnest(%s::text[], %s::timestamptz[]) AS v(id, available_at)
                    WHERE a.announcement_id = v.id AND a.available_at IS DISTINCT FROM v.available_at
                """, (ids, times))
                changed += result.rowcount
    return scanned, changed


def main():
    import psycopg

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    calendar = TradingCalendar.load()
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        scanned, changed = recompute(conn, calendar)
    logging.getLogger(__name__).info("公告可用时间重算完成，扫描 %d 行，变更 %d 行。", scanned, changed)


if __name__ == "__main__":
    main()
