"""评测实验室的接口，路径都以 /evals 开头。耗时的"一键跑"起后台任务，页面按任务编号查进度。"""

import os
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from backend.buyback import FIELDS
from backend.common import db, prompts
from backend.common.context import Context
from backend.extraction import OriginalUnavailable

from . import cards, config, gold, jobs, runner, samples, scoring, silver
from .normalize import FIELD_LABELS

router = APIRouter(prefix="/evals")
PROMPT_NAME = "buyback_extract"


def _guard(call):
    """把各模块"现在做不了"的异常转成带中文原因的 HTTP 错误。"""
    try:
        return call()
    except (gold.GoldError, silver.SilverError) as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    except OriginalUnavailable as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    except prompts.PromptUnavailable as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def _visible(announcement_id, ctx):
    """回放时还看不到的公告，和不存在的一样回 404（金标、银标页面会带出公告内容）。"""
    with db.session(ctx) as conn:
        found = conn.execute(
            "SELECT 1 FROM raw_announcements WHERE announcement_id = %s AND available_at <= app_as_of()",
            (announcement_id,)).fetchone()
    if not found:
        raise HTTPException(404, "找不到这份公告")


class Target(BaseModel):
    """测哪一版：提示词版本、路由、开不开思考。"""

    prompt_version: str = Field(min_length=1, max_length=40)
    route: str = config.MAIN_ROUTE
    thinking: bool = False
    fresh: bool = False  # 不接着用已有的运行，重新真跑一遍
    concurrency: int = Field(4, ge=1, le=16)

    def checked(self):
        _guard(lambda: config.check_route(self.route))
        _guard(lambda: prompts.get(PROMPT_NAME, self.prompt_version))
        return self


@router.get("/options")
def options():
    """页面上的下拉框要用的：提示词版本、路由、候选模型、字段名。"""
    versions = [item for item in prompts.versions(PROMPT_NAME) if not item["placeholder"]]
    return {
        "prompt_versions": [{"version": item["version"], "source": item["source"], "note": item["note"]}
                            for item in versions],
        "routes": [{"route": route, "label": config.ROUTE_LABELS[route]} for route in config.ROUTES],
        "candidates": list(config.CANDIDATES),
        "fields": [{"field": name, "label": FIELD_LABELS[name]} for name in FIELDS],
        "explain": scoring.EXPLAIN,
        # 网关记的费用是美元；页面上顺带换成人民币给个量级，汇率可用环境变量 USD_CNY 改。
        "usd_cny": float(os.getenv("USD_CNY", "7.2")),
    }


@router.get("/overview")
def overview():
    with db.connect() as conn:
        progress = gold.summary(conn)
        progress.pop("docs")
        return {
            "coverage": samples.coverage(conn=conn), "gold": progress, "silver": silver.stats(conn),
            "spot": silver.latest_spot_batch(conn), "scorecards": cards.recent(8, conn),
            "levels_version": scoring.read_levels(conn)["version"],
        }


# ---- 任务 ----

@router.get("/jobs/{job_id}")
def job(job_id: int):
    found = jobs.read(job_id)
    if found is None:
        raise HTTPException(404, "没有这个任务")
    return found


@router.get("/jobs")
def latest_job(kind: str):
    return {"job": jobs.latest(kind)}


# ---- 金标 ----

@router.get("/gold")
def gold_summary():
    return gold.summary()


@router.post("/gold/finish")
def gold_finish():
    return _guard(gold.finish)


@router.get("/gold/{announcement_id}")
def gold_doc(announcement_id: str, ctx: Context):
    _visible(announcement_id, ctx)
    return _guard(lambda: gold.doc(announcement_id))


@router.get("/gold/{announcement_id}/locate")
def gold_locate(announcement_id: str, ctx: Context, q: str = Query(min_length=1, max_length=500)):
    _visible(announcement_id, ctx)
    return {"items": _guard(lambda: gold.locate(announcement_id, q))}


class ReviewIn(BaseModel):
    field: str
    action: Literal["confirm", "correct"]
    value: str | None = Field(None, max_length=500)
    page: int | None = Field(None, ge=1)
    quote: str | None = Field(None, max_length=2000)
    note: str | None = Field(None, max_length=2000)


@router.post("/gold/{announcement_id}/review", status_code=201)
def gold_review(announcement_id: str, body: ReviewIn, ctx: Context):
    return _guard(lambda: gold.review(
        announcement_id, body.field, body.action, value=body.value, page=body.page, quote=body.quote,
        note=body.note, role=ctx.role))


# ---- 银标 ----

@router.get("/silver")
def silver_stats():
    with db.connect() as conn:
        return {"stats": silver.stats(conn), "spot": silver.latest_spot_batch(conn),
                "holdout_views": silver.holdout_views(conn)}


class SpotIn(BaseModel):
    size: int = Field(10, ge=1, le=50)
    seed: int | None = None


@router.post("/silver/spot", status_code=201)
def spot_new(body: SpotIn | None = None):
    body = body or SpotIn()
    return _guard(lambda: silver.new_spot_batch(size=body.size, seed=body.seed))


@router.get("/silver/spot/{batch_id}")
def spot_summary(batch_id: int):
    return _guard(lambda: silver.spot_summary(batch_id))


@router.post("/silver/spot/{batch_id}/finish")
def spot_finish(batch_id: int):
    return _guard(lambda: silver.spot_finish(batch_id))


@router.get("/silver/spot/{batch_id}/{announcement_id}")
def spot_doc(batch_id: int, announcement_id: str, ctx: Context):
    _visible(announcement_id, ctx)
    return _guard(lambda: silver.spot_doc(batch_id, announcement_id))


class CellVerdict(BaseModel):
    field: str
    verdict: Literal["right", "wrong"]
    note: str | None = Field(None, max_length=2000)


class SpotJudgeIn(BaseModel):
    verdicts: list[CellVerdict] = Field(min_length=1, max_length=8)


@router.post("/silver/spot/{batch_id}/{announcement_id}", status_code=201)
def spot_judge(batch_id: int, announcement_id: str, body: SpotJudgeIn, ctx: Context):
    return _guard(lambda: silver.spot_judge(
        batch_id, announcement_id, [item.model_dump() for item in body.verdicts], role=ctx.role))


# ---- 成绩单 ----

@router.post("/baseline", status_code=202)
def baseline(body: Target, lesson: int = Query(3, ge=0, le=99)):
    """一键测基线：金标加日常银标各跑一遍。返回任务编号，结果在任务的 result 里（一张成绩单）。"""
    body.checked()

    def work(task):
        return cards.baseline(
            body.prompt_version, route=body.route, thinking=body.thinking, fresh=body.fresh,
            concurrency=body.concurrency, lesson=lesson,
            progress=lambda name, done, total: task.progress(
                stage={"gold": "金标", "silver": "银标"}.get(name, name), done=done, total=total))

    estimates = {}
    with db.connect() as conn:
        counts = {"gold": conn.execute("SELECT count(*) AS n FROM eval_set_items WHERE set_name = 'gold'").fetchone()["n"],
                  "silver": conn.execute("SELECT count(*) AS n FROM eval_silver WHERE split = 'daily'").fetchone()["n"]}
        estimates = runner.estimate(sum(counts.values()), route=body.route, thinking=body.thinking,
                                    prompt_version=body.prompt_version, concurrency=body.concurrency, conn=conn)
    return {"job_id": jobs.start("baseline", body.model_dump(), work), "counts": counts,
            "estimate": estimates}


@router.get("/scorecards")
def scorecards(limit: int = Query(30, ge=1, le=200)):
    return {"items": cards.recent(limit), "explain": scoring.EXPLAIN}


@router.get("/scorecards/{card_id}")
def scorecard(card_id: int):
    card = cards.read(card_id)
    if card is None:
        raise HTTPException(404, "没有这张成绩单")
    return {**card, "gold_rows": scoring.field_rows(card["gold"]),
            "silver_rows": scoring.field_rows(card["silver"]), "explain": scoring.EXPLAIN}


# ---- 留出那份只看一次 ----

@router.post("/holdout/reveal", status_code=202)
def holdout_reveal(body: Target, ctx: Context):
    body.checked()
    seen = [view for view in silver.holdout_views()
            if (view["prompt_version"], view["route"], view["thinking"]) ==
            (body.prompt_version, body.route, body.thinking)]
    if seen:
        return {"already": True, "view": seen[0]}
    role = ctx.role

    def work(task):
        return silver.reveal_holdout(body.prompt_version, route=body.route, thinking=body.thinking,
                                     role=role, concurrency=body.concurrency,
                                     progress=task.step("留出的银标"))

    return {"already": False, "job_id": jobs.start("holdout", body.model_dump(), work)}
