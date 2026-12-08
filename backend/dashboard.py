"""首页数据库探活与上海自然日的网关费用。"""

import os

import psycopg
from fastapi import APIRouter, HTTPException

router = APIRouter()


@router.get("/health/db")
def database_health():
    try:
        with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=2) as conn:
            conn.execute("SELECT 1").fetchone()
    except psycopg.Error:
        raise HTTPException(503, "数据库暂时不可达") from None
    return {"status": "ok"}


@router.get("/spend/today")
def today_spend():
    try:
        with psycopg.connect(os.environ["COST_DATABASE_URL"], connect_timeout=2) as conn:
            conn.execute("SET LOCAL statement_timeout = '2s'")
            (total,) = conn.execute("SELECT public.fw_today_spend()").fetchone()
    except psycopg.Error:
        raise HTTPException(503, "网关费用暂不可读") from None
    return {"amount": str(total), "currency": "USD", "timezone": "Asia/Shanghai"}
