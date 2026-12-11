"""按证券、上海公告日期核对两边有没有公告，同一方案再核数字。"""

import hashlib
import json
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal

from psycopg.types.json import Jsonb

from backend.common import effects
from backend.common.context import SHANGHAI

FIELDS = {
    "amount_lower": "计划回购金额区间-下限",
    "amount_upper": "计划回购金额区间-上限",
    "price_cap": "计划回购价格区间",
    "repurchased_amount": "已回购金额",
}
LABELS = {
    "matched": "一致",
    "ours_only": "只有我方有",
    "theirs_only": "只有对方有",
    "different": "数字不一致",
}
REASONS = {
    "extraction": "我方抽错",
    "definition": "口径不同",
    "lag": "时间差",
    "unpaired": "配不上对",
}
METRIC = "两个来源对账一致的比例"
DAY = "(a.announced_at AT TIME ZONE 'Asia/Shanghai')::date"
RULE = (
    "按六位证券代码和上海公告自然日配对。对方使用最新公告日期，每个证券日只计一次。"
    "仅对同日唯一可配的方案比较两侧都有的金额上下限、价格上限和已回购金额。"
    "金额以元、价格以元/股作十进制精确比较。缺值、无法区分的多方案只核公告存在。"
    "一致率为一致证券日除以双方证券日并集，含仅核存在的一致。"
)


def normalized(row):
    code = row["股票代码"].strip()
    if len(code) != 6 or not code.isascii() or not code.isdigit():
        raise ValueError("第二来源股票代码无效")
    values = {}
    for field, column in FIELDS.items():
        value = row[column].strip()
        if value:
            amount = Decimal(value)
            if not amount.is_finite() or amount < 0:
                raise ValueError(f"第二来源的{column}无效")
            values[field] = str(amount)
    plan = row["回购起始时间"].strip()
    return {
        "code": code,
        "day": date.fromisoformat(row["最新公告日期"]),
        "plan": date.fromisoformat(plan).isoformat() if plan else None,
        "stage": row["实施进度"],
        "values": values,
    }


def compare(ours, theirs):
    """多方案先找唯一同首日；缺首日仅在双方唯一时配对，一个对方方案至多用一次。"""
    pairs = []
    events = [row for row in ours if row["event_id"] is not None]
    plan_counts = Counter(row["first_plan_date"] for row in events)
    for row in events:
        if plan_counts[row["first_plan_date"]] > 1:
            continue
        plan = str(row["first_plan_date"]) if row["first_plan_date"] else None
        candidates = [item for item in theirs if plan and item["plan"] == plan]
        if (
            not candidates
            and len(events) == len(theirs) == 1
            and (not plan or not theirs[0]["plan"])
        ):
            candidates = theirs
        if len(candidates) != 1:
            continue
        partner = candidates[0]
        for field in FIELDS:
            a, b = row[field], partner["values"].get(field)
            if a is not None and b is not None:
                pairs.append(
                    {
                        "field": field,
                        "ours": str(a),
                        "theirs": b,
                        "id": row["announcement_id"],
                        "equal": Decimal(a) == Decimal(b),
                    }
                )
    status = "ours_only" if not theirs else "theirs_only" if not ours else "matched"
    if any(not item["equal"] for item in pairs):
        status = "different"
    return status, {
        "fields": pairs,
        "source_rows": len(theirs),
        "plans": [{k: item[k] for k in ("plan", "stage", "values")} for item in theirs],
        "events": len(events),
    }


def grouped(local, remote):
    left, right = defaultdict(list), defaultdict(list)
    for row in local:
        left[row["code"], row["day"]].append(row)
    for row in remote:
        right[row["code"], row["day"]].append(row)
    for code, day in sorted(left.keys() | right.keys()):
        local_rows = left[code, day]
        status, comparison = compare(local_rows, right[code, day])
        yield (code, day, status, [r["announcement_id"] for r in local_rows], comparison)


def prepare(conn, remote, source, observed, start=None, end=None):
    # 锁住生产同一批快照与状态的工作，失败时一并回滚。
    conn.execute("SELECT pg_advisory_xact_lock(409,9)")
    bounds = conn.execute(
        f"""
        SELECT min({DAY}) AS start,max({DAY}) AS stop,app_as_of() AS known FROM raw_announcements a
        WHERE topic='share_buyback' AND NOT code_needs_review AND available_at<=least(app_as_of(),%s)
    """,
        (observed,),
    ).fetchone()
    if observed > bounds["known"]:
        raise ValueError("第二来源文件的留存时刻晚于本次对账，无法使用")
    start, end = start or bounds["start"], end or bounds["stop"]
    if end:
        end = min(end, observed.astimezone(SHANGHAI).date())
    if not start or not end or end < start:
        raise ValueError("对账区间为空，请检查回购公告目录和起止日期")
    local = conn.execute(
        f"""
        SELECT left(a.security_code,6) AS code, {DAY} AS day, a.announcement_id,
            e.id AS event_id, e.first_plan_date, e.amount_lower, e.amount_upper,
            e.price_cap,e.repurchased_amount
        FROM raw_announcements a LEFT JOIN fn_get_buyback_as_of(least(app_as_of(),%s)) e USING (announcement_id)
        WHERE a.topic='share_buyback' AND NOT a.code_needs_review AND a.available_at<=least(app_as_of(),%s)
            AND {DAY} BETWEEN %s AND %s
        ORDER BY code,day,a.announcement_id
    """,
        (observed, observed, start, end),
    ).fetchall()
    remote = [row for row in remote if start <= row["day"] <= end]
    rows = list(grouped(local, remote))
    digest = hashlib.sha256()
    for item in ((RULE, start, end, source, observed), *rows):
        digest.update(json.dumps(item, default=str, ensure_ascii=False, sort_keys=True).encode())
    token = digest.hexdigest()
    latest = conn.execute(
        "SELECT id,signature FROM reconciliation_runs ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if latest and latest["signature"].split("/", 1)[0] == token:
        return latest["id"]
    # 中间做过其他范围或不同快照时，这次重新对账须成为最新批次，并同步目录状态。
    if latest:
        token = f"{token}/{latest['id']}"
    new = conn.execute(
        """
        INSERT INTO reconciliation_runs(signature,start_date,end_date,observed_at,source)
        VALUES (%s,%s,%s,%s,%s) RETURNING id
    """,
        (token, start, end, observed, Jsonb(source)),
    ).fetchone()["id"]
    ids_by_status = defaultdict(list)
    with conn.cursor().copy("""
        COPY reconciliation_details(run_id,code,report_day,status,announcement_ids,comparison)
        FROM STDIN
    """) as copy:
        for code, day, status, ids, result in rows:
            copy.write_row((new, code, day, status, ids, Jsonb(result)))
            ids_by_status[status].extend(ids)
    for status, ids in ids_by_status.items():
        if ids:
            conn.execute(
                """
                UPDATE raw_announcements SET reconciliation_status=%s
                WHERE announcement_id=ANY(%s) AND reconciliation_status<>%s
            """,
                (status, ids, status),
            )
    if rows:
        matches = sum(row[2] == "matched" for row in rows)
        effects.record(
            "reconcile",
            METRIC,
            round(Decimal(matches) * 100 / len(rows), 12),
            unit="%",
            version=f"证券日/{new}",
            lesson=9,
            sample_size=len(rows),
            note=f"{matches}/{len(rows)}；{start} 至 {end}",
            conn=conn,
        )
    return new
