"""智能问数页面和课前检查的接口。"""

from time import monotonic
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Path
from pydantic import BaseModel, Field, StringConstraints, model_validator

from backend.common import db, llm
from backend.common.context import Context

from . import generation, service
from .quiz import Q, items
from .report import export_report, report

router = APIRouter(prefix="/query")
Run = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$", min_length=32, max_length=32)]
RunPath = Annotated[str, Path(pattern=r"^[a-f0-9]{32}$", min_length=32, max_length=32)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1500)]


class Draft(BaseModel):
    quiz_no: int | None = Field(None, ge=1, le=10)
    quiz_run: Run | None = None
    question: Text | None = None

    @model_validator(mode="after")
    def choose(self):
        if bool(self.quiz_no) != bool(self.quiz_run) or bool(self.question) == bool(self.quiz_no):
            raise ValueError("请填写自由提问，或同时指定十问的轮次和题号")
        return self


class Rejection(BaseModel):
    comment: Text
    field: Literal["sample", "cutoff", "dedup", "nulls"]


@router.get("/questions")
def questions():
    return {"items": items()}


@router.get("/ready")
def ready(ctx: Context):
    with db.session(ctx) as conn:
        missing = [
            no
            for no, q in enumerate(Q, 1)
            if not generation.cached(conn, no, "model")
            or (q.trap and not generation.cached(conn, no, "trap"))
        ]
    if missing:
        raise HTTPException(409, f"以下题目的课前草稿或靶子未就绪：{missing}")
    return {"questions": 10, "planted": 6}


@router.post("/draft")
def draft(body: Draft, ctx: Context):
    with db.session(ctx) as conn:
        return service.start(conn, ctx, body.question, body.quiz_no, body.quiz_run)


@router.post("/{index}/confirm")
def confirm(index: int, ctx: Context):
    with db.session(ctx) as conn:
        return service.confirm(conn, ctx, index)


@router.post("/{index}/reject")
def reject(index: int, body: Rejection, ctx: Context):
    # 即使再生成时网关失败，本次打回的原话也已落库。重试同一编号继续。
    with db.session(ctx) as conn:
        existing = service.reject(conn, ctx, index, body.field, body.comment)
    if existing:
        return existing
    with db.session(ctx) as conn:
        started = monotonic()
        try:
            return service.revise(conn, ctx, index)
        except (llm.LLMError, HTTPException) as error:
            if isinstance(error, HTTPException) and error.status_code != 422:
                raise
            service.record_failed_revision(
                conn, ctx, index, max(1, round((monotonic() - started) * 1000))
            )
            failure = error
    raise failure


@router.get("/runs/{run}")
def progress(run: RunPath, ctx: Context):
    with db.session(ctx) as conn:
        return report(conn, ctx, run)


@router.post("/runs/{run}/metrics")
def metrics(run: RunPath, ctx: Context):
    with db.session(ctx) as conn:
        return report(conn, ctx, run, record=True)


@router.get("/runs/{run}/export")
def export(run: RunPath, ctx: Context):
    return export_report(progress(run, ctx), run)


@router.post("/readonly")
def readonly(ctx: Context):
    return service.readonly_demo(ctx)


@router.post("/immutable")
def immutable(ctx: Context):
    return service.readonly_demo(ctx, "app")
