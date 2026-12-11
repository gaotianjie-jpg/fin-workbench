"""课前逐份检查归档文件。按物理路径复用结果，读坏或超时的文件留待重跑。"""

import argparse
import hashlib
import os
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from backend.common import db
from backend.extraction.pages import OriginalUnavailable, open_original

YEAR = "extract(year FROM a.announced_at AT TIME ZONE 'Asia/Shanghai')::integer"


def inspect(item):
    """有字即止；第一页无字时必须看完其余各页才归为无可抽文字。"""
    with open_original(item) as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != item["sha256"]:
            raise ValueError("原件校验码不符")
        size = os.fstat(stream.fileno()).st_size
        for args in (["-f", "1", "-l", "1"], []):
            stream.seek(0)
            result = subprocess.run(
                ["pdftotext", "-enc", "UTF-8", *args, "-", "-"],
                stdin=stream,
                capture_output=True,
                timeout=90,
                check=False,
            )
            if result.returncode:
                raise ValueError("原件无法打开或抽字")
            if result.stdout.decode("utf-8").strip():
                return size, True
        return size, False


def attempt(item):
    try:
        return inspect(item)
    except OriginalUnavailable as exc:
        if exc.status_code == 503:
            raise
        return exc.detail
    except (ValueError, subprocess.TimeoutExpired) as exc:
        return str(exc)


def inventory(limit=None, workers=4):
    if not shutil.which("pdftotext"):
        raise RuntimeError("宿主机缺少 Poppler 的 pdftotext，安装后重跑")
    with db.connect() as conn:
        items = conn.execute(
            f"""
            SELECT DISTINCT ON ({YEAR}, a.sha256) a.announcement_id, a.announcement_time_ms,
                   a.local_path,a.sha256,{YEAR} AS archive_year
            FROM raw_announcements a
            LEFT JOIN archive_inventory i ON i.sha256=a.sha256 AND i.archive_year={YEAR}
            WHERE a.topic='share_buyback' AND a.sha256 IS NOT NULL AND i.sha256 IS NULL
            ORDER BY {YEAR}, a.sha256, a.announcement_id LIMIT %s
        """,
            (limit,),
        ).fetchall()
    failed = 0
    with ThreadPoolExecutor(workers) as pool, db.connect() as conn:
        for start in range(0, len(items), 64):
            batch = items[start : start + 64]
            for row, result in zip(batch, pool.map(attempt, batch), strict=True):
                if isinstance(result, str):
                    print(row["announcement_id"], result, flush=True)
                    failed += 1
                    continue
                conn.execute(
                    """INSERT INTO archive_inventory (archive_year,sha256,bytes,has_text)
                    VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                    (row["archive_year"], row["sha256"], *result),
                )
            conn.commit()
            if start % 1024 == 0:
                print(f"盘点 {start + len(batch)}/{len(items)}，失败 {failed}", flush=True)
    print(f"本次检查 {len(items)} 个文件，失败 {failed} 个", flush=True)
    return failed


def import_failures(path):
    """只认底座 fetch_pdfs 收尾给出的失败行；历史故障在归档补齐后从待处理清单移出。"""
    with Path(path).open(encoding="utf-8") as log, db.connect() as conn:
        for line in log:
            if match := re.fullmatch(r"\s*失败 (\d+)：(.+)\s*", line.rstrip()):
                conn.execute(
                    """INSERT INTO archive_download_failures (announcement_id,reason)
                    SELECT announcement_id,%s FROM raw_announcements WHERE announcement_id=%s
                    ON CONFLICT DO NOTHING""",
                    (match[2], match[1]),
                )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--workers", type=int, default=4, choices=range(1, 9))
    parser.add_argument("--failure-log")
    args = parser.parse_args()
    if args.failure_log:
        import_failures(args.failure_log)
    raise SystemExit(bool(inventory(args.limit, args.workers)))


if __name__ == "__main__":
    main()
