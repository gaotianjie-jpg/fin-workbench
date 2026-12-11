"""供预测、回测读取截至回放时刻已发布的行情。"""

from datetime import date

from fastapi import APIRouter, HTTPException, Query

from backend.common import db
from backend.common.context import Context

router = APIRouter()


def prices_as_of(conn, security_code, start, end):
    return conn.execute(
        """SELECT security_code,trade_date,adjusted_close,turnover,sw_level1_industry,
                  industry_index_level,available_at
           FROM pit_daily_market
           WHERE security_code=%s AND trade_date BETWEEN %s AND %s AND available_at<=app_as_of()
           ORDER BY trade_date""",
        (security_code, start, end),
    ).fetchall()


@router.get("/market/daily")
def daily(ctx: Context, start: date, end: date, security_code: str = Query(
        pattern=r"^[0-9]{6}\.(SH|SZ|BJ)$")):
    if end < start:
        raise HTTPException(422, "止日必须不早于起日")
    with db.session(ctx) as conn:
        return {"items": prices_as_of(conn, security_code, start, end)}
