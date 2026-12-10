"""命令行入口。按请求的日期范围采集，完整重跑可补齐新增目录。"""

import argparse
import fcntl
import os
from datetime import date, datetime, time, timedelta
from pathlib import Path

from .ingest import Checkpoint, run
from .pdf_volume import VolumeUnavailable, require_pdf_volume
from .rules import SHANGHAI, TradingCalendar
from .source import PLATES, Archive, CatalogSource
from .verify import date_range, verify_days


class CatalogStore:
    def __init__(self, conn):
        self.conn = conn

    def stored_days(self):
        rows = self.conn.execute("""
            SELECT (announced_at AT TIME ZONE 'Asia/Shanghai')::date AS day FROM raw_announcements
            UNION SELECT catalog_date FROM catalog_scan_audits
            WHERE expected_count > 0 OR actual_count > 0
            ORDER BY day
        """).fetchall()
        return [day for (day,) in rows]

    def counts_by_plate(self, day):
        start = datetime.combine(day, time.min, SHANGHAI)
        return dict(self.conn.execute("""
            SELECT coalesce(catalog_plate, lower(exchange)), count(DISTINCT announcement_id)
            FROM raw_announcements
            WHERE announced_at >= %s AND announced_at < %s
            GROUP BY 1
        """, (start, start + timedelta(days=1))).fetchall())

    def finish_day(self, day, expected, fetched_ids):
        """核实本轮编号已持久化，按库内历次累计的不同编号数写入当次审计。"""
        start = datetime.combine(day, time.min, SHANGHAI)
        with self.conn.transaction(), self.conn.cursor() as cur:
            cur.execute("""
                SELECT announcement_id, coalesce(catalog_plate, lower(exchange))
                FROM raw_announcements WHERE announced_at >= %s AND announced_at < %s
            """, (start, start + timedelta(days=1)))
            persisted = {plate: set() for plate in PLATES}
            for announcement_id, plate in cur:
                if plate in persisted:
                    persisted[plate].add(announcement_id)
            for plate in PLATES:
                missing = fetched_ids[plate] - persisted[plate]
                if missing:
                    raise RuntimeError(f"{day} {plate} 有 {len(missing)} 个已采编号未在该板块入库")
            cur.executemany("""
                INSERT INTO catalog_scan_audits(catalog_date, plate, expected_count, actual_count)
                VALUES (%s, %s, %s, %s)
            """, [(day, p, expected[p], len(persisted[p])) for p in PLATES])
        return {p: expected[p] - len(persisted[p]) for p in PLATES}

    def archives(self, ids):
        records = self.conn.execute(
            """SELECT announcement_id, local_path, sha256 FROM raw_announcements
               WHERE announcement_id = ANY(%s) AND sha256 IS NOT NULL""",
            (ids,),
        ).fetchall()
        return {aid: Archive(path, sha) for aid, path, sha in records}

    def commit_page(self, rows):
        with self.conn.transaction(), self.conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO raw_announcements
                   (announcement_id, security_code, security_name, exchange, title, topic, official_url,
                    announcement_time_ms, announced_at, available_at, local_path, sha256, catalog_plate)
                   VALUES (%(announcement_id)s, %(security_code)s, %(security_name)s, %(exchange)s,
                           %(title)s, %(topic)s, %(official_url)s, %(announcement_time_ms)s,
                           %(announced_at)s, %(available_at)s, %(local_path)s, %(sha256)s, %(catalog_plate)s)
                   ON CONFLICT (announcement_id) DO UPDATE SET catalog_plate = EXCLUDED.catalog_plate
                   WHERE EXCLUDED.catalog_plate IS NOT NULL
                     AND raw_announcements.catalog_plate IS DISTINCT FROM EXCLUDED.catalog_plate""",
                [{"catalog_plate": None, **row} for row in rows],
            )
            cur.executemany(
                """UPDATE raw_announcements SET local_path = %(local_path)s, sha256 = %(sha256)s
                   WHERE announcement_id = %(announcement_id)s AND sha256 IS NULL""",
                [row for row in rows if row["sha256"] is not None],
            )


def main():
    parser = argparse.ArgumentParser(description="采集指定日期范围的公告目录，可选归档原件。")
    parser.add_argument("--start", type=date.fromisoformat, help="起始日期，含当日")
    parser.add_argument("--end", type=date.fromisoformat, help="结束日期，含当日")
    parser.add_argument("--verify", action="store_true", help="只核对数量，省略日期时检查已入库的日期")
    parser.add_argument("--pdf", choices=["none", "buyback", "all"], default="none", help="原件归档范围")
    options = parser.parse_args()
    if bool(options.start) != bool(options.end) or not (options.verify or options.start):
        parser.error("请同时指定 --start 和 --end")
    if options.start and options.start > options.end:
        parser.error("开始日期不能晚于结束日期")
    if not options.verify and options.pdf != "none":
        try:
            require_pdf_volume()
        except VolumeUnavailable as exc:
            parser.exit(1, f"{exc}\n")
    import psycopg

    data_dir = Path(os.getenv("DATA_DIR") or "~/.fin-workbench-data").expanduser().resolve()
    repo = Path(__file__).resolve().parents[2]
    if data_dir == repo or repo in data_dir.parents:
        parser.error("DATA_DIR 必须位于仓库外")
    state = data_dir / "catalog"
    state.mkdir(parents=True, exist_ok=True)
    with (state / "collector.lock").open("a") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.exit(1, "已有采集器在使用此数据目录。\n")
        with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
            source, store = CatalogSource(), CatalogStore(conn)
            if options.verify:
                days = date_range(options.start, options.end) if options.start else store.stored_days()
                raise SystemExit(int(bool(verify_days(days, source, store))))
            checkpoint = Checkpoint(state / f"{options.start}_{options.end}_{options.pdf}.json")
            try:
                batches = run(options.start, options.end, options.pdf, data_dir, TradingCalendar.load(),
                              source, store, checkpoint)
            except OSError:
                # 采集中的拔盘也给出同一条提示。盘仍可用时保留原始网络或文件错误。
                if options.pdf != "none":
                    try:
                        require_pdf_volume()
                    except VolumeUnavailable as exc:
                        parser.exit(1, f"{exc}\n")
                raise
            print(f"采集完成，本次已提交 {batches} 批公告。")


if __name__ == "__main__":
    main()
