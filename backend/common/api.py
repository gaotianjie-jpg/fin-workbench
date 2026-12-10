"""公共层的接口：效果指标、对错反馈、模型调用记录。"""

import math
from datetime import datetime
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from . import alerts, db, effects, feedback, llm, prompts
from .context import Context

router = APIRouter()


@router.get("/effects")
def read_effects(stage: str | None = None, lesson: int | None = Query(None, ge=0, le=99),
                 history: int = Query(20, ge=1, le=200)):
    return {"items": effects.read(stage=stage, lesson=lesson, history=history),
            "stages": list(effects.STAGES)}


class FeedbackIn(BaseModel):
    object_type: str = Field(pattern=r"^[a-z][a-z0-9_]*$", max_length=64)
    object_id: str = Field(min_length=1, max_length=200)
    field: str = Field("", max_length=64)
    verdict: Literal["right", "wrong"]
    note: str | None = Field(None, max_length=2000)
    context: dict = Field(default_factory=dict)


@router.post("/feedback", status_code=201)
def write_feedback(body: FeedbackIn, ctx: Context):
    return feedback.record(body.object_type, body.object_id, body.verdict, field=body.field,
                           note=body.note, context=body.context, role=ctx.role,
                           trace_id=ctx.trace_id)


@router.get("/feedback")
def read_feedback(object_type: str | None = None, object_id: str | None = None,
                  field: str | None = None, limit: int = Query(100, ge=1, le=500)):
    return feedback.read(object_type=object_type, object_id=object_id, field=field, limit=limit)


CALLS = """
    SELECT id, trace_id, purpose, route, model, input_tokens, output_tokens, reasoning_tokens,
           cost_usd, ttft_ms, total_ms, status, error, streamed, thinking, gateway_call_id, created_at
    FROM llm_calls
    WHERE (%(purpose)s::text IS NULL OR purpose = %(purpose)s)
      AND (%(trace_id)s::text IS NULL OR trace_id = %(trace_id)s)
    ORDER BY id DESC LIMIT %(limit)s
"""


def _finite(rows):
    """数值列里万一有 NaN、无穷大（约束加上之前写进来的），当作空值，不让整个接口 500。"""
    for row in rows:
        for key, value in row.items():
            if isinstance(value, Decimal) and (not value.is_finite() or not math.isfinite(float(value))):
                row[key] = None
    return rows


@router.get("/llm/calls")
def llm_calls(purpose: str | None = None, trace_id: str | None = None,
              limit: int = Query(50, ge=1, le=500)):
    with db.connect() as conn:
        return {"items": _finite(conn.execute(
            CALLS, {"purpose": purpose, "trace_id": trace_id, "limit": limit}).fetchall())}


@router.get("/llm/stats")
def llm_stats(purpose: str | None = None, route: str | None = None, since: str | None = None):
    try:
        moment = datetime.fromisoformat(since) if since else None
    except ValueError:
        raise HTTPException(400, "since 须为 ISO 时刻") from None
    return {"items": _finite(llm.stats(purpose=purpose, route=route, since=moment))}


class PromptIn(BaseModel):
    body: str = Field(min_length=1, max_length=100_000)
    version: str | None = Field(None, max_length=40)
    note: str | None = Field(None, max_length=2000)


def _prompt(call):
    try:
        return call()
    except prompts.PromptUnavailable as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc


@router.get("/prompts/{name}")
def prompt_list(name: str):
    return {"name": name, "versions": _prompt(lambda: prompts.versions(name))}


@router.post("/prompts/{name}", status_code=201)
def prompt_save(name: str, body: PromptIn, ctx: Context):
    return _prompt(lambda: prompts.save(name, body.body, version=body.version, note=body.note,
                                        role=ctx.role))


@router.get("/prompts/{name}/{version}")
def prompt_read(name: str, version: str):
    return _prompt(lambda: prompts.get(name, version))


class AlertIn(BaseModel):
    level: Literal["info", "warning", "critical"]
    source: str = Field(min_length=1, max_length=100)
    title: str = Field(min_length=1, max_length=200)
    detail: str | None = Field(None, max_length=5000)
    dedup_key: str | None = Field(None, max_length=200)


class AckIn(BaseModel):
    note: str | None = Field(None, max_length=2000)


@router.post("/alerts", status_code=201)
def alert_fire(body: AlertIn):
    return alerts.fire(body.level, body.source, body.title, detail=body.detail,
                       dedup_key=body.dedup_key)


@router.get("/alerts")
def alert_list(active: bool = False, after_id: int | None = Query(None, ge=0),
               limit: int = Query(50, ge=1, le=500)):
    # 带了 after_id 就是在轮询新告警：从游标之后按编号从小到大给，一条不跳；不带是看列表，新的在前。
    return {"items": alerts.read(active=active, after_id=after_id or 0, limit=limit,
                                 oldest_first=after_id is not None)}


@router.post("/alerts/{alert_id}/ack")
def alert_ack(alert_id: int, ctx: Context, body: AckIn | None = None):
    row = alerts.ack(alert_id, role=ctx.role, note=body.note if body else None)
    if row is None:
        raise HTTPException(404, "找不到这条告警")
    return row
