"""第九课的归档盘点、目录核对和原件校验。"""

import hashlib

from fastapi import APIRouter, HTTPException, Query

from backend.archive.inventory import YEAR
from backend.common import db, effects
from backend.common.context import Context
from backend.extraction.pages import OriginalUnavailable, open_original

router = APIRouter()
VISIBLE = "a.topic='share_buyback' AND a.available_at <= app_as_of()"


def overview(conn, offset):
    years = conn.execute(f"""
        WITH files AS (
            SELECT {YEAR} AS year, a.sha256, count(*) AS docs, i.bytes, i.has_text
            FROM raw_announcements a LEFT JOIN archive_inventory i
                ON i.archive_year={YEAR} AND i.sha256=a.sha256 AND i.inspected_at<=app_as_of()
            WHERE {VISIBLE}
            GROUP BY 1,2,i.bytes,i.has_text
        )
        SELECT year, sum(docs)::int AS total,
            coalesce(sum(docs) FILTER (WHERE sha256 IS NOT NULL AND
                (NOT app_is_replay() OR bytes IS NOT NULL)),0)::int AS archived,
            count(bytes)::int AS inspected_files,
            coalesce(sum(docs) FILTER(WHERE bytes IS NOT NULL),0)::int AS inspected_docs,
            sum(bytes)::bigint AS bytes,
            coalesce(sum(docs) FILTER(WHERE has_text IS FALSE),0)::int AS scanned
        FROM files GROUP BY year ORDER BY year
    """).fetchall()
    # 同一板块补抓以后使用本回放时刻所见的最新核对。
    audit = conn.execute("""
        WITH latest AS (
            SELECT DISTINCT ON(catalog_date,plate) catalog_date,plate,difference
            FROM catalog_scan_audits WHERE fetched_at<=app_as_of()
            ORDER BY catalog_date,plate,id DESC
        ), days AS (
            SELECT catalog_date,count(*) AS plates,bool_or(difference<>0) AS differs,
                   sum(difference) AS gap FROM latest GROUP BY 1
        )
        SELECT count(*) FILTER(WHERE plates=3) AS days,
               count(*) FILTER(WHERE plates<3) AS partial,
               count(*) FILTER(WHERE plates=3 AND differs) AS different,
               sum(gap) FILTER(WHERE plates=3) AS net_gap FROM days
    """).fetchone()
    failures = conn.execute(
        f"""
        SELECT f.announcement_id,a.security_code,f.reason,f.recorded_at
        FROM archive_download_failures f JOIN raw_announcements a USING(announcement_id)
        WHERE {VISIBLE} AND f.recorded_at<=app_as_of()
          AND (NOT app_is_replay() AND a.sha256 IS NULL OR app_is_replay() AND NOT EXISTS (
              SELECT 1 FROM archive_inventory i WHERE i.sha256=a.sha256
                AND i.archive_year={YEAR} AND i.inspected_at<=app_as_of()))
        ORDER BY f.recorded_at DESC,f.announcement_id,f.reason LIMIT 31 OFFSET %s
    """,
        (offset,),
    ).fetchall()
    return {
        "years": years,
        "audit": audit,
        "failures": failures[:30],
        "more_failures": len(failures) > 30,
    }


@router.get("/archive")
def archive(ctx: Context, offset: int = Query(0, ge=0)):
    with db.session(ctx) as conn:
        return {**overview(conn, offset), "replay": ctx.replaying}


@router.post("/archive/verify")
def verify(ctx: Context, count: int = Query(5, ge=1, le=100)):
    if ctx.replaying:
        raise HTTPException(409, "请切回现在，再抽查盘上的原件")
    with db.session(ctx) as conn:
        items = conn.execute(
            f"""SELECT announcement_id,local_path,sha256,announcement_time_ms
            FROM raw_announcements a WHERE {VISIBLE} AND sha256 IS NOT NULL
            ORDER BY random() LIMIT %s""",
            (count,),
        ).fetchall()
        rows = []
        for item in items:
            try:
                with open_original(item) as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                ok = digest == item["sha256"]
                detail = "一致" if ok else "校验码不同"
            except OriginalUnavailable as exc:
                if exc.status_code == 503:
                    raise HTTPException(503, exc.detail) from exc
                ok, detail = False, exc.detail
            rows.append({"id": item["announcement_id"], "ok": ok, "detail": detail})
        matches = sum(r["ok"] for r in rows)
        rate = 100 * matches / len(rows) if rows else None
        if rows:
            effects.record(
                "parse",
                "归档校验码一致率",
                round(rate, 12),
                unit="%",
                lesson=9,
                version="sha256",
                sample_size=len(rows),
                note=f"{matches}/{len(rows)}",
                conn=conn,
            )
        return {"items": rows, "matches": matches, "total": len(rows), "percent": rate}
