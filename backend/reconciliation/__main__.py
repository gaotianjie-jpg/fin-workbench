"""一次课前对账。显式 --snapshot 重放已采的全表 CSV，否则复用当天的完整下载。"""

import argparse
import csv
import hashlib
import json
import tempfile
from datetime import date, datetime
from importlib.metadata import version
from pathlib import Path

from backend.common import db
from backend.common.context import SHANGHAI
from backend.reconciliation.service import FIELDS, normalized, prepare

DEFAULT_DIR = Path.home() / ".fin-workbench-data/reports/04/reconciliation"


def download(path):
    import akshare
    from akshare.utils import http

    from backend.market.throttle import limited_http

    path.parent.mkdir(parents=True, exist_ok=True)
    with limited_http():
        frame = akshare.stock_repurchase_em()
        response = http.get(
            "https://datacenter-web.eastmoney.com/api/data/v1/get",
            params={
                "reportName": "RPTA_WEB_GETHGLIST_NEW",
                "columns": "DIM_SCODE",
                "source": "WEB",
                "pageSize": "1",
                "pageNumber": "1",
            },
        )
        response.raise_for_status()
        expected = int(response.json()["result"]["count"])
    if len(frame) != expected:
        raise ValueError(f"东方财富报 {expected} 行，实际取得 {len(frame)} 行，请重新采集")
    if frame.empty or not {"股票代码", "最新公告日期", *FIELDS.values()} <= set(frame.columns):
        raise ValueError("东方财富回购全表为空或缺少必需列，保留上次结果")
    with tempfile.NamedTemporaryFile(
        dir=path.parent, mode="w", encoding="utf-8", delete=False, prefix=".fetch-"
    ) as tmp:
        pending = Path(tmp.name)
    try:
        frame.to_csv(pending, index=False)
        read_snapshot(pending)
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)


def read_snapshot(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        rows = [normalized(row) for row in reader]
    if not rows:
        raise ValueError("快照为空，无法对账")
    days = [row["day"] for row in rows]
    plans = [row["plan"] for row in rows if row["plan"]]
    source = {
        "interface": "stock_repurchase_em",
        "columns": reader.fieldnames,
        "rows": len(rows),
        "codes": len({r["code"] for r in rows}),
        "earliest": min(days).isoformat(),
        "latest": max(days).isoformat(),
        "first_plan": min(plans, default=None),
        "last_plan": max(plans, default=None),
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }
    return rows, source


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=date.fromisoformat)
    parser.add_argument("--end", type=date.fromisoformat)
    parser.add_argument("--snapshot", type=Path)
    args = parser.parse_args()
    today = datetime.now(SHANGHAI).date().isoformat()
    path = args.snapshot or DEFAULT_DIR / f"stock_repurchase_em-{today}.csv"
    if not args.snapshot and not path.exists():
        download(path)
    remote, source = read_snapshot(path)
    # 导入文件的修改时刻作为本地留存时刻；另存数据库登记时刻，把回放边界放在两者之后。
    observed = datetime.fromtimestamp(path.stat().st_mtime, SHANGHAI)
    with db.session() as conn:
        rid = prepare(conn, remote, source, observed, args.start, args.end)
        rows = conn.execute(
            """
            SELECT status,count(*) AS n FROM reconciliation_details WHERE run_id=%s GROUP BY status
        """,
            (rid,),
        ).fetchall()
    print(
        json.dumps(
            {
                "批次": rid,
                "本机AKShare版本": version("akshare"),
                "第二来源": source,
                "对账证券日": rows,
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
