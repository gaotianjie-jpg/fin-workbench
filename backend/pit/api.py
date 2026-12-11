"""时点规则卡、公告四个时间、规则对照与未来数据试读。"""

from fastapi import APIRouter, HTTPException

from backend.catalog.rules import TradingCalendar
from backend.common import db, feedback
from backend.common.context import Context

from . import chain_api, future, rules

router = APIRouter()
router.include_router(chain_api.router)


@router.get("/pit/rules")
def rule_card():
    return {"version": rules.VERSION, "rules": rules.RULES}


@router.post("/pit/rules/confirm")
def confirm(ctx: Context):
    with db.session(ctx) as conn:
        feedback.record("pit_rule_card", rules.VERSION, "right", role=ctx.role,
                        context={"rules": rules.RULES}, trace_id=ctx.trace_id, conn=conn)
        confirmed = conn.execute("SELECT clock_timestamp() AS time").fetchone()["time"]
    return {**rule_card(), "confirmed_at": confirmed}


@router.get("/pit/announcement/{announcement_id}")
def announcement(announcement_id: str, ctx: Context):
    with db.session(ctx) as conn:
        row = conn.execute("""
            SELECT announcement_id, title, event_at, announced_at, ingested_at, available_at, exchange
            FROM lesson_announcements WHERE announcement_id = %s
        """, (announcement_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "找不到这份公告，或该时点还看不到它")
    return {**row, "reason": rules.explanation(row, TradingCalendar.load())}


@router.post("/pit/future")
def try_future(ctx: Context):
    with db.session(ctx) as conn:
        return future.probe(conn, ctx.as_of)


@router.get("/pit/stats")
def statistics(ctx: Context):
    with db.session(ctx) as conn:
        return rules.stats(conn)
