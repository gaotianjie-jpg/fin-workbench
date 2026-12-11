"""给已登记目录、尚未归档的公告补下载原件。只访问原件站点，不重扫目录。"""

import argparse
import fcntl
import os
from pathlib import Path
from time import sleep
from urllib.error import HTTPError

from .pdf_volume import VolumeUnavailable, open_pdf_root, require_pdf_volume
from .rules import announced_time
from .source import CatalogSource

RETRY_WAITS = (5, 30, 120)
GONE = (403, 404, 410)

# 按编号的散列排序：顺序固定又与时间无关，任何一段前缀都是全体的随机样本，
# 中断后重跑从没下完的地方接着来。
_PENDING = """
    SELECT announcement_id, official_url, announcement_time_ms
    FROM raw_announcements
    WHERE topic = %s AND sha256 IS NULL {window}
    ORDER BY md5(announcement_id)
    LIMIT %s
"""
PENDING = _PENDING.format(window="")
PENDING_WINDOW = _PENDING.format(window="AND announced_at >= %s AND announced_at < %s")
SAVE = """
    UPDATE raw_announcements SET local_path = %s, sha256 = %s
    WHERE announcement_id = %s AND sha256 IS NULL
"""


def fetch(conn, source, root_fd, topic, limit, batch=200, report=print, record_failure=None, *,
          window=None):
    """返回（已归档份数，失败的编号和原因）。单份失败记下来继续，不让整批作废。"""
    # 调度器只下载运行日期窗口内的原件；原有命令仍扫描整个主题。
    pending = PENDING_WINDOW if window is not None else PENDING
    done, failed = 0, {}
    while done < limit:
        params = (topic, *(window or ()), min(batch, limit - done) + len(failed))
        rows = conn.execute(pending, params).fetchall()
        rows = [row for row in rows if row[0] not in failed][: limit - done]
        if not rows:
            break
        for announcement_id, url, milliseconds in rows:
            year = announced_time(milliseconds).year
            saved = None
            for wait in (*RETRY_WAITS, None):
                try:
                    saved = source.archive(url, root_fd, year)
                    break
                except HTTPError as error:
                    if error.code in GONE or wait is None:
                        # 来源已撤下的原件：跳过并记入失败清单。
                        failed[announcement_id] = f"HTTP {error.code}"
                        break
                except ValueError as error:
                    # 不是 PDF 的附件、长度对不上：重试也没用。
                    failed[announcement_id] = str(error)
                    break
                except OSError as error:
                    # 先分清是盘掉了还是网络抖动；盘掉了立刻停。
                    require_pdf_volume()
                    if wait is None:
                        failed[announcement_id] = str(error)
                        break
                report(f"{announcement_id} 下载失败，{wait} 秒后重试", flush=True)
                sleep(wait)
            if saved is None:
                if record_failure is not None:
                    record_failure(announcement_id, failed[announcement_id])
                continue
            conn.execute(SAVE, (saved.local_path, saved.sha256, announcement_id))
            done += 1
            if done % 100 == 0:
                report(f"已归档 {done} 份，失败 {len(failed)} 份", flush=True)
    return done, failed


def main():
    parser = argparse.ArgumentParser(description="给已登记的公告补下载原件。")
    parser.add_argument("--topic", default="share_buyback", help="主题，默认回购")
    parser.add_argument("--limit", type=int, default=10**9, help="最多下载多少份，默认全部")
    options = parser.parse_args()
    try:
        require_pdf_volume()
    except VolumeUnavailable as exc:
        parser.exit(1, f"{exc}\n")
    import psycopg

    state = Path(os.getenv("DATA_DIR") or "~/.fin-workbench-data").expanduser() / "catalog"
    state.mkdir(parents=True, exist_ok=True)
    with (state / "pdf-fetch.lock").open("a") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.exit(1, "已有原件下载在跑。\n")
        with (psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn,
              open_pdf_root() as root_fd):
            def record_failure(announcement_id, reason):
                conn.execute("""
                    INSERT INTO archive_download_failures (announcement_id,reason)
                    VALUES (%s,%s) ON CONFLICT DO NOTHING
                """, (announcement_id, reason))

            done, failed = fetch(conn, CatalogSource(), root_fd, options.topic, options.limit,
                                 record_failure=record_failure)
    print(f"原件下载结束：归档 {done} 份，失败 {len(failed)} 份。")
    for announcement_id, reason in sorted(failed.items()):
        print(f"  失败 {announcement_id}：{reason}")


if __name__ == "__main__":
    main()
