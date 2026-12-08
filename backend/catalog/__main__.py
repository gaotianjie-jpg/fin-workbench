"""命令行入口。按请求的日期范围采集，完整重跑可补齐新增目录。"""

import argparse
import fcntl
import os
from datetime import date
from pathlib import Path

from .ingest import Checkpoint, run
from .rules import TradingCalendar
from .source import Archive, CatalogSource


class CatalogStore:
    def __init__(self, conn):
        self.conn = conn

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
                    announcement_time_ms, announced_at, available_at, local_path, sha256)
                   VALUES (%(announcement_id)s, %(security_code)s, %(security_name)s, %(exchange)s,
                           %(title)s, %(topic)s, %(official_url)s, %(announcement_time_ms)s,
                           %(announced_at)s, %(available_at)s, %(local_path)s, %(sha256)s)
                   ON CONFLICT (announcement_id) DO NOTHING""",
                rows,
            )
            cur.executemany(
                """UPDATE raw_announcements SET local_path = %(local_path)s, sha256 = %(sha256)s
                   WHERE announcement_id = %(announcement_id)s AND sha256 IS NULL""",
                [row for row in rows if row["sha256"] is not None],
            )


def main():
    parser = argparse.ArgumentParser(description="采集指定日期范围的公告目录，可选归档原件。")
    parser.add_argument("--start", required=True, type=date.fromisoformat, help="起始日期，含当日")
    parser.add_argument("--end", required=True, type=date.fromisoformat, help="结束日期，含当日")
    parser.add_argument("--pdf", choices=["none", "buyback", "all"], default="none", help="原件归档范围")
    options = parser.parse_args()
    import psycopg

    calendar = TradingCalendar.load()
    data_dir = Path(os.getenv("DATA_DIR") or "~/.fin-workbench-data").expanduser().resolve()
    repo = Path(__file__).resolve().parents[2]
    if data_dir == repo or repo in data_dir.parents:
        parser.error("DATA_DIR 必须位于仓库外")
    state = data_dir / "catalog"
    state.mkdir(parents=True, exist_ok=True)
    checkpoint = Checkpoint(state / f"{options.start}_{options.end}_{options.pdf}.json")
    with (state / "collector.lock").open("a") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.exit(1, "已有采集器在使用此数据目录。\n")
        with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
            pages = run(options.start, options.end, options.pdf, data_dir, calendar,
                        CatalogSource(), CatalogStore(conn), checkpoint)
            print(f"采集完成，本次已提交 {pages} 页。")


if __name__ == "__main__":
    main()
