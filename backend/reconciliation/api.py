"""浏览对账批次、原件出处与人工归因。导出走同一时点、同一快照。"""

from datetime import date
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel

from backend.archive.api import overview
from backend.common import db
from backend.common.context import Context

from .service import FIELDS, LABELS, REASONS, RULE

router = APIRouter(prefix="/reconciliation")
Status = Literal["matched", "ours_only", "theirs_only", "different"]


def visible(conn, run):
    return conn.execute(
        """
        SELECT * FROM reconciliation_runs WHERE recorded_at<=app_as_of() AND observed_at<=app_as_of()
            AND (%s::bigint IS NULL OR id=%s)
        ORDER BY recorded_at DESC,id DESC LIMIT 1
    """,
        (run, run),
    ).fetchone()


def totals(conn, rid):
    grouped = conn.execute(
        """
        SELECT status,count(*) AS n,
               count(*) FILTER (WHERE comparison->'fields' <> '[]'::jsonb) AS checked,
               sum(jsonb_array_length(comparison->'fields')) AS fields
        FROM reconciliation_details WHERE run_id=%s GROUP BY status
    """,
        (rid,),
    ).fetchall()
    counts = dict.fromkeys(LABELS, 0)
    for row in grouped:
        counts[row["status"]] = row["n"]
    reviewed = conn.execute(
        """
        SELECT reason,count(*) AS n FROM (
            SELECT DISTINCT ON (code,report_day) reason FROM reconciliation_reviews
            WHERE run_id=%s AND recorded_at<=app_as_of() ORDER BY code,report_day,recorded_at DESC,id DESC
        ) latest GROUP BY reason
    """,
        (rid,),
    ).fetchall()
    reasons = dict.fromkeys(REASONS, 0)
    for row in reviewed:
        reasons[row["reason"]] = row["n"]
    total = sum(counts.values())
    return {
        "counts": counts,
        "total": total,
        "rate": 100 * counts["matched"] / total if total else None,
        "checked": sum(r["checked"] for r in grouped),
        "fields": sum(r["fields"] for r in grouped),
        "presence_only": sum(r["n"] - r["checked"] for r in grouped if r["status"] == "matched"),
        "reasons": reasons,
    }


DETAIL = """
    SELECT d.code,d.report_day,d.status,d.announcement_ids,d.comparison,r.reason
    FROM reconciliation_details d LEFT JOIN LATERAL (
        SELECT reason FROM reconciliation_reviews v WHERE v.run_id=d.run_id
            AND v.code=d.code AND v.report_day=d.report_day AND v.recorded_at<=app_as_of()
        ORDER BY v.recorded_at DESC,v.id DESC LIMIT 1
    ) r ON true
    WHERE d.run_id=%(rid)s AND (%(status)s::text IS NULL OR d.status=%(status)s)
    ORDER BY d.report_day DESC,d.code
"""


@router.get("")
def report(
    ctx: Context,
    run: int | None = None,
    status: Status | None = None,
    offset: int = Query(0, ge=0),
    limit: int = Query(25, ge=1, le=100),
):
    with db.session(ctx) as conn:
        batch = visible(conn, run)
        if not batch:
            if run is not None:
                raise HTTPException(404, "找不到这个对账批次")
            return {"run": None, "items": []}
        stats = totals(conn, batch["id"])
        rows = conn.execute(
            DETAIL + " LIMIT %(limit)s OFFSET %(offset)s",
            {"rid": batch["id"], "status": status, "limit": limit, "offset": offset},
        ).fetchall()
    return {
        "run": batch,
        "stats": stats,
        "items": rows,
        "labels": LABELS,
        "reasons": REASONS,
        "rule": RULE,
    }


class Review(BaseModel):
    run: int
    code: str
    day: date
    reason: Literal["extraction", "definition", "lag", "unpaired"]


@router.post("/reviews")
def classify(body: Review, ctx: Context):
    if ctx.replaying:
        raise HTTPException(409, "切回当前时点后可以记录差异原因")
    with db.session(ctx) as conn:
        if not visible(conn, body.run):
            raise HTTPException(404, "找不到这个对账批次")
        saved = conn.execute(
            """
            INSERT INTO reconciliation_reviews(run_id,code,report_day,reason,role_code)
            SELECT run_id,code,report_day,%s,%s FROM reconciliation_details
            WHERE run_id=%s AND code=%s AND report_day=%s AND status<>'matched' RETURNING id
        """,
            (body.reason, ctx.role, body.run, body.code, body.day),
        ).fetchone()
        if not saved:
            raise HTTPException(404, "找不到这条差异")
        return saved


def archive_section(conn):
    # 归档全库与对账批次取数范围不同，单列导出/回放时点以及校验样本量。
    state = overview(conn, 0)
    audit = state["audit"]
    clock = conn.execute("SELECT app_as_of() AS t").fetchone()["t"]
    lines = ["### 目录与原件", "", f"全库统计时点 {clock}。"]
    if audit["days"]:
        lines.append(
            f"三板块均已核对 {audit['days']} 天，其中 {audit['different']} 天有差额，"
            f"净差额 {audit['net_gap']} 条；仅有部分板块记录的日期 {audit['partial']} 天。"
        )
    else:
        lines.append(
            f"尚无三板块齐全的目录核对记录，仅有部分板块记录的日期 {audit['partial']} 天。"
        )
    years = state["years"]
    lines.append(
        f"可见回购目录共 {sum(y['total'] for y in years)} 份，已归档 {sum(y['archived'] for y in years)} 份。"
    )
    for year in years:
        lines.append(f"- {year['year']} 年已归档 {year['archived']}/{year['total']} 份。")
    verified = conn.execute("""
        SELECT sample_size,note,recorded_at FROM effect_metrics
        WHERE lesson=9 AND stage='parse' AND metric='归档校验码一致率'
          AND recorded_at<=app_as_of() ORDER BY recorded_at DESC,id DESC LIMIT 1
    """).fetchone()
    lines.append(
        (
            f"最近一次抽查 {verified['sample_size']} 份，校验相同份数/抽样份数为 {verified['note']}，"
            f"抽查时刻 {verified['recorded_at']}。"
        )
        if verified
        else "此时点尚无原件校验码抽查记录。"
    )
    return lines


@router.get("/export")
def export(ctx: Context, run: int | None = None):
    with db.session(ctx) as conn:
        batch = visible(conn, run)
        if not batch:
            raise HTTPException(404, "此时点还没有对账快照")
        rid = batch["id"]
        stats = totals(conn, rid)
        rate = "未计算" if stats["rate"] is None else f"{stats['rate']:.4f}%"
        source = batch["source"]
        lines = [
            "# 数据来源对账报告",
            "",
            f"批次 {rid}，上海公告日 {batch['start_date']} 至 {batch['end_date']}。",
            f"主来源为巨潮回购目录及已归档原件的抽取。第二来源为东方财富，经 AKShare 的 {source['interface']} 取得。",
            f"第二来源完整快照 {source['rows']} 行、{source['codes']} 只证券，文件留存于 {batch['observed_at']}。",
            f"快照 SHA-256 为 {source['sha256']}。",
            "",
            *archive_section(conn),
            "",
            "### 对账结果",
            "",
            RULE,
            "",
            f"一致率 {rate}（{stats['counts']['matched']}/{stats['total']}）。",
            f"仅核存在的一致有 {stats['presence_only']} 个证券日，实际比过数字 {stats['checked']} 个证券日、{stats['fields']} 项。",
        ]
        lines.extend(f"- {label} {stats['counts'][key]} 个证券日" for key, label in LABELS.items())
        lines.extend(["", "### 人工归因", ""])
        lines.extend(
            f"- {label} {stats['reasons'][key]} 个证券日" for key, label in REASONS.items()
        )
        lines.extend(
            [
                "",
                "### 逐项明细",
                "",
                "|证券|上海公告日|对账|我方公告编号|数字（我方 / 对方）|归因|",
                "|---|---|---|---|---|---|",
            ]
        )
        with conn.cursor(name="reconcile_export") as cur:
            cur.execute(DETAIL, {"rid": rid, "status": None})
            for row in cur:
                fields = "、".join(
                    f"{FIELDS[p['field']]} {p['ours']} / {p['theirs']}"
                    for p in row["comparison"]["fields"]
                )
                reason = REASONS.get(row["reason"], "待核对" if row["status"] != "matched" else "—")
                lines.append(
                    f"|{row['code']}|{row['report_day']}|{LABELS[row['status']]}|"
                    f"{'、'.join(row['announcement_ids']) or '—'}|{fields or '—'}|{reason}|"
                )
    return Response(
        "\n".join(lines) + "\n",
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="reconciliation-{rid}.md"',
        },
    )
