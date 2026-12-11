"""原件核验、选型和导出。"""

from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, HTTPException
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

from backend.common import db
from backend.common.context import Context
from backend.parsing.service import export_report, record_metrics, snapshot

router = APIRouter()


class Selection(BaseModel):
    engine: Literal["pdfplumber", "docling"]


@router.get("/parsing")
def comparison(ctx: Context, announcement_id: str | None = None):
    with db.session(ctx) as conn:
        if announcement_id is not None and not conn.execute(
            "SELECT 1 FROM raw_announcements WHERE announcement_id=%s AND available_at<=app_as_of()",
            (announcement_id,),
        ).fetchone():
            raise HTTPException(404, "找不到这份公告")
        return snapshot(conn, announcement_id)


@router.post("/parsing/choice")
def save_choice(selection: Selection, ctx: Context):
    if ctx.replaying:
        raise HTTPException(409, "回放时只能查看当时的选择，请切回现在后保存")
    with db.session(ctx) as conn:
        return conn.execute(
            """
            INSERT INTO parser_choices(engine,role_code) VALUES(%s,%s)
            RETURNING engine,role_code,created_at
        """,
            (selection.engine, ctx.role),
        ).fetchone()


@router.post("/parsing/metrics")
def measure(ctx: Context):
    if ctx.replaying:
        raise HTTPException(409, "回放时只能查看当时的结果，请切回现在后登记")
    with db.session(ctx) as conn:
        return record_metrics(conn)


@router.get("/parsing/report")
def report(ctx: Context):
    with db.session(ctx) as conn:
        content = export_report(snapshot(conn))
    return PlainTextResponse(
        content,
        media_type="text/markdown",
        headers={
            "Content-Disposition": "attachment; filename*=UTF-8''" + quote("解析工具选型意见.md")
        },
    )
