"""预测账本与回测。改变状态的操作只能在当前时点进行。"""

from contextlib import contextmanager
from datetime import date
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from backend.common import db
from backend.common.context import Context
from backend.predict import backtest, live, memory, rules, weights

router = APIRouter(prefix="/predict", tags=["预测账本"])
Pool = Literal["all", "first_plan"]
Features = Literal["title", "extract"]


@contextmanager
def writing(ctx):
    if ctx.replaying:
        raise HTTPException(409, "当前正在回放，切回现在后才能登记操作。")
    try:
        with db.session(ctx) as conn:
            yield conn
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/ledger")
def ledger_view(ctx: Context, features: Features = "title"):
    with db.session(ctx) as conn:
        card = rules.latest(conn)
        results = backtest.dashboard(conn, pool=card["choices"]["pool"], feature_set=features)
        return {
            "rule": card,
            "live": live.dashboard(conn),
            "replay": results["replay"],
            "split": results["split"],
            "opening": results["opening"],
            "replaying": ctx.replaying,
        }


@router.post("/rule")
def edit_rule(form: rules.RuleChoices, ctx: Context):
    with writing(ctx) as conn:
        return rules.save(conn, form, ctx.role)


@router.post("/drill")
def drill(ctx: Context):
    with writing(ctx) as conn:
        return live.drill(conn, pool=rules.latest(conn)["choices"]["pool"])


@router.get("/verify")
def verify(ctx: Context):
    with db.session(ctx) as conn:
        return live.verify(conn)


@router.get("/recheck")
def recheck(ctx: Context):
    with db.session(ctx) as conn:
        return live.recheck(conn)


class MarkReport(BaseModel):
    run_id: int = Field(gt=0)
    picked: list[str] = Field(max_length=30)


@router.get("/backtest")
def backtest_view(ctx: Context, pool: Pool = "first_plan", features: Features = "title"):
    with db.session(ctx) as conn:
        data = backtest.dashboard(conn, pool=pool, feature_set=features)
        batch = memory.latest_batch(conn, pool, features)
        return {
            **data,
            "weights": weights.view(conn, batch=batch),
            "memory": memory.summary(conn, batch=batch),
            "replaying": ctx.replaying,
        }


@router.get("/memory")
def memory_view(
    ctx: Context,
    pool: Pool = "first_plan",
    features: Features = "title",
    cutoff: date | None = None,
    noise_pp: float | None = Query(None, ge=0, le=100),
):
    with db.session(ctx) as conn:
        return memory.summary(
            conn, batch=memory.latest_batch(conn, pool, features), cutoff=cutoff, noise_pp=noise_pp
        )


@router.post("/seal")
def open_seal(ctx: Context, pool: Pool = "first_plan", features: Features = "title"):
    with writing(ctx) as conn:
        return backtest.open_seal(conn, ctx.role, pool=pool, feature_set=features)


@router.post("/stress")
def stress(ctx: Context, pool: Pool = "first_plan", features: Features = "title"):
    with writing(ctx) as conn:
        return backtest.destructive(conn, pool=pool, feature_set=features)


@router.post("/audit")
def audit(form: MarkReport, ctx: Context):
    with writing(ctx) as conn:
        return backtest.audit(conn, form.run_id, form.picked, ctx.role)


@router.post("/weights")
def update_weights(ctx: Context):
    with writing(ctx) as conn:
        return weights.update(conn)
