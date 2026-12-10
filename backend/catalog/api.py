"""公告目录的接口：列表筛选、单份详情、原件流。回放时只给当时已经能用的公告。"""

from datetime import date
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse

from backend.common import db
from backend.common.context import Context
from backend.extraction.pages import OriginalUnavailable, open_original, read_pages

router = APIRouter()

COLUMNS = """
    announcement_id, security_code, security_name, exchange, code_needs_review, title, topic,
    official_url, announced_at AS published_at, announcement_time_known, available_at,
    (sha256 IS NOT NULL) AS has_original
"""
SHANGHAI_DAY = "(announced_at AT TIME ZONE 'Asia/Shanghai')::date"


def like_pattern(text):
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


@router.get("/announcements")
def announcements(
    ctx: Context,
    limit: int = Query(30, ge=1, le=100),
    offset: int = Query(0, ge=0),
    topic: str | None = Query(None, description="主题，如 share_buyback"),
    has_original: bool | None = Query(None, description="是否已有原件"),
    security_code: str | None = Query(None, description="证券代码，六位数字或带后缀"),
    start: Annotated[date | None, Query(description="挂网日期起（上海，含）")] = None,
    end: Annotated[date | None, Query(description="挂网日期止（上海，含）")] = None,
    q: str | None = Query(None, max_length=100, description="标题关键词"),
    count: bool = Query(False, description="是否同时返回符合条件的总数"),
):
    where, values = [], {"limit": limit + 1, "offset": offset}
    if ctx.replaying:
        where.append("available_at <= app_as_of()")
    if topic:
        where.append("topic = %(topic)s")
        values["topic"] = topic
    if has_original is not None:
        where.append("sha256 IS NOT NULL" if has_original else "sha256 IS NULL")
    if security_code and security_code.strip():
        code = security_code.strip().upper()
        where.append("(security_code = %(code)s OR security_code LIKE %(code_prefix)s)")
        values.update(code=code, code_prefix=like_pattern(code)[1:-1] + ".%")
    if start:
        where.append(f"{SHANGHAI_DAY} >= %(start)s")
        values["start"] = start
    if end:
        where.append(f"{SHANGHAI_DAY} <= %(end)s")
        values["end"] = end
    if q and q.strip():
        where.append("title ILIKE %(q)s")
        values["q"] = like_pattern(q.strip())
    condition = ("WHERE " + " AND ".join(where)) if where else ""
    with db.session(ctx) as conn:
        items = conn.execute(
            f"""
            SELECT {COLUMNS} FROM raw_announcements {condition}
            ORDER BY announced_at DESC, announcement_id DESC
            LIMIT %(limit)s OFFSET %(offset)s
            """,
            values,
        ).fetchall()
        total = None
        if count:
            total = conn.execute(
                f"SELECT count(*) AS n FROM raw_announcements {condition}", values
            ).fetchone()["n"]
    result = {"items": items[:limit], "has_more": len(items) > limit, "offset": offset}
    if count:
        result["total"] = total
    return result


def visible(announcement_id, ctx):
    """取一份公告；不存在，或回放时点还看不到，都报 404。"""
    with db.session(ctx) as conn:
        item = conn.execute(
            f"""
            SELECT {COLUMNS}, local_path, sha256, announcement_time_ms, catalog_plate, ingested_at
            FROM raw_announcements
            WHERE announcement_id = %s AND (NOT app_is_replay() OR available_at <= app_as_of())
            """,
            (announcement_id,),
        ).fetchone()
    if item is None:
        raise HTTPException(404, "找不到这份公告" + ("，或回放时点还看不到它" if ctx.replaying else ""))
    return item


@router.get("/announcements/{announcement_id}")
def announcement(announcement_id: str, ctx: Context):
    item = visible(announcement_id, ctx)
    item["archived"] = item["has_original"]
    del item["local_path"], item["announcement_time_ms"]
    return item


@router.get("/announcements/{announcement_id}/pdf")
def announcement_pdf(announcement_id: str, ctx: Context):
    item = visible(announcement_id, ctx)
    opened = open_original(item)
    try:
        stream = opened.__enter__()
    except OriginalUnavailable as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc

    def chunks():
        try:
            while block := stream.read(256 * 1024):
                yield block
        finally:
            opened.__exit__(None, None, None)

    return StreamingResponse(chunks(), media_type="application/pdf", headers={
        "Content-Disposition": f'inline; filename="{item["sha256"]}.pdf"',
        # 这份原件在别的回放时点可能还不该给，浏览器不许留着复用。
        "Cache-Control": "no-store",
    })


@router.get("/announcements/{announcement_id}/pages")
def announcement_pages(announcement_id: str, ctx: Context):
    """每页的文字，和抽取时核对原句用的是同一份（pdfplumber，先核对 SHA-256）。"""
    item = visible(announcement_id, ctx)
    try:
        pages = read_pages(item)
    except OriginalUnavailable as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    return {"announcement_id": announcement_id, "count": len(pages),
            "pages": [{"page": number, "text": text} for number, text in enumerate(pages, 1)]}
