"""课堂用更正案例和可复用的事件雷达版本链接口。"""

from datetime import date

from fastapi import APIRouter, Query

from backend.common import db
from backend.common.context import Context

from . import chains

router = APIRouter()


@router.get("/pit/cases")
def cases(ctx: Context, selected_id: str | None = Query(None, max_length=128)):
    with db.session(ctx) as conn:
        return {"items": chains.case_list(conn, selected_id)}


@router.get("/pit/chain")
def chain(ctx: Context, first_plan_date: date, security_code: str = Query(min_length=1, max_length=32)):
    with db.session(ctx) as conn:
        return {"items": chains.history(conn, security_code, first_plan_date)}


@router.post("/pit/score")
def score(ctx: Context):
    with db.session(ctx) as conn:
        return chains.score(conn)
