"""评测实验室的接口，路径都以 /evals 开头。耗时的"一键跑"起后台任务，页面按任务编号查进度。"""

import os
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from backend.buyback import FIELDS
from backend.common import db, prompts
from backend.common.context import Context
from backend.extraction import OriginalUnavailable

from . import (
    cards,
    checks,
    compare,
    config,
    gold,
    jobs,
    runner,
    samples,
    scoring,
    selection,
    silver,
    variants,
)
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


def _usd_cny():
    try:
        from backend.lab import pricing
        return float(pricing.current()["usd_cny"])
    except Exception:  # noqa: BLE001 汇率只是给个量级，取不到就用环境变量或缺省值
        return float(os.getenv("USD_CNY", "7.1"))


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
        # 网关记的费用是美元；页面上顺带换成人民币给个量级。汇率用成本测算页（第 1 课）定的那个。
        "usd_cny": _usd_cny(),
    }


@router.get("/overview")
def overview():
    with db.connect() as conn:
        progress = gold.summary(conn)
        progress.pop("docs")
        return {
            "coverage": samples.coverage(conn=conn), "sampling": samples.sampling_note(conn),
            "gold": progress, "silver": silver.stats(conn),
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


# ---- 第 4 课：四种自动核查、错误分级清单、对表、待审池 ----

class ChecksIn(Target):
    sample: Literal["new", "gold"] = "new"  # new：没有答案的新公告；gold：金标那 20 份
    size: int = Field(10, ge=1, le=50)
    judge_route: str | None = None


@router.get("/checks")
def checks_latest():
    with db.connect() as conn:
        latest = checks.latest_batch("checks", conn)
        return {"batch": latest, "bias": checks.latest_batch("judge_bias", conn),
                "labels": checks.CHECK_LABELS, "variants": variants.VARIANTS,
                "default_variant": variants.DEFAULT, "reword_route": variants.REWORD_ROUTE}


@router.post("/checks", status_code=202)
def checks_run(body: ChecksIn):
    body.checked()
    if body.judge_route:
        _guard(lambda: config.check_route(body.judge_route))

    def work(task):
        return checks.run_checks(
            prompt_version=body.prompt_version, route=body.route, thinking=body.thinking,
            sample=body.sample, size=body.size, judge_route=body.judge_route,
            concurrency=body.concurrency,
            progress=lambda stage, done, total: task.progress(stage=stage, done=done, total=total))

    with db.connect() as conn:
        estimate = runner.estimate(body.size * 3, route=body.route, thinking=body.thinking,
                                   prompt_version=body.prompt_version, concurrency=body.concurrency, conn=conn)
    return {"job_id": jobs.start("checks", body.model_dump(), work), "estimate": estimate}


@router.get("/checks/variant")
def checks_variant(prompt_version: str):
    """换个说法问用的那一版提示词长什么样。改写稿还没生成时 reworded 为空。"""
    original = _guard(lambda: prompts.get(PROMPT_NAME, prompt_version)).body
    try:
        reworded = variants.reworded(prompt_version, create=False)
    except prompts.PromptUnavailable:
        reworded = None
    return {"prompt_version": prompt_version, "original": original, "reworded": reworded,
            "reorder_note": variants.reorder("").strip()}


@router.get("/checks/{batch_id}/flagged")
def checks_flagged(batch_id: int, check: Literal["rules", "twice", "judge", "paraphrase"]):
    return {"items": checks.flagged(batch_id, check)}


class BiasIn(BaseModel):
    prompt_version: str = Field(min_length=1, max_length=40)
    authors: list[str] = Field(default_factory=lambda: [config.MAIN_ROUTE, config.SECOND_ROUTE],
                               min_length=2, max_length=3)
    judges: list[str] | None = None  # 缺省就是 authors 这几款自己当评委
    limit: int = Field(20, ge=1, le=20)
    concurrency: int = Field(4, ge=1, le=16)


@router.post("/checks/bias", status_code=202)
def checks_bias(body: BiasIn):
    """评委偏不偏：几家各自在金标上抽一遍（抽过的接着用），再让每个评委把每一家的结果都评一遍。"""
    judges = body.judges or body.authors
    for route in (*body.authors, *judges):
        _guard(lambda route=route: config.check_route(route))
    _guard(lambda: prompts.get(PROMPT_NAME, body.prompt_version))

    def work(task):
        run_ids = []
        for route in body.authors:
            card = cards.baseline(body.prompt_version, route=route, lesson=None, sets=("gold",),
                                  concurrency=body.concurrency,
                                  progress=lambda name, done, total, route=route: task.progress(
                                      stage=f"{route} 先抽一遍金标", done=done, total=total))
            if card["stopped"]:
                raise ValueError(f"{route} 没抽完：{card['stopped']}")
            run_ids.append(card["gold_run_id"])
        return checks.judge_bias(author_runs=run_ids, judges=judges, limit=body.limit,
                                 concurrency=body.concurrency,
                                 progress=lambda stage, done, total: task.progress(stage=stage, done=done, total=total))

    return {"job_id": jobs.start("judge_bias", body.model_dump(), work)}


@router.get("/levels")
def levels_read():
    return scoring.read_levels()


class LevelIn(BaseModel):
    key: str
    level: Literal["fatal", "serious", "minor", "ignore"]
    note: str | None = Field(None, max_length=1000)


class LevelsIn(BaseModel):
    items: list[LevelIn] = Field(min_length=1, max_length=50)


@router.post("/levels", status_code=201)
def levels_save(body: LevelsIn, ctx: Context):
    return _guard(lambda: scoring.save_levels([item.model_dump() for item in body.items], role=ctx.role))


@router.get("/reconcile")
def reconcile_latest(batch_id: int | None = None):
    with db.connect() as conn:
        latest = checks.batch(batch_id, conn) if batch_id else checks.latest_batch("checks", conn)
        if latest is None:
            return {"batch": None}
        return {"batch": latest, "docs": checks.reconcile_docs(latest["batch_id"], conn),
                "result": checks.reconcile(latest["batch_id"], conn=conn)}


@router.post("/reconcile/{batch_id}/record")
def reconcile_record(batch_id: int):
    """把对表的一致比例登记成第 4 课的效果数字。"""
    return _guard(lambda: checks.reconcile(batch_id, lesson=4))


@router.get("/reconcile/{batch_id}/{announcement_id}")
def reconcile_doc(batch_id: int, announcement_id: str, ctx: Context):
    _visible(announcement_id, ctx)
    return _guard(lambda: checks.reconcile_doc(batch_id, announcement_id))


@router.get("/pool")
def pool(limit: int = Query(200, ge=1, le=1000)):
    return checks.pending_pool(limit)


# ---- 第 5 课：错例分类、前后对比 ----

@router.get("/errors")
def errors(card_id: int | None = None):
    """一张成绩单背后的全部错格，按字段和哪种错归类。带原句，只给登录的工作台看，不进仓库。"""
    return compare.error_cases(card_id)


@router.get("/compare")
def compare_read(base: str, new: str, route: str = config.MAIN_ROUTE, thinking: bool = False,
                 new_route: str | None = None):
    return _guard(lambda: compare.compare(base, new, route=config.check_route(route),
                                          new_route=new_route and config.check_route(new_route),
                                          thinking=thinking))


class CompareIn(BaseModel):
    base: str = Field(min_length=1, max_length=40)
    new: str = Field(min_length=1, max_length=40)
    route: str = config.MAIN_ROUTE
    thinking: bool = False
    rerun_base: bool = False  # 把改之前那版再真跑一遍，量两遍之间的波动
    concurrency: int = Field(4, ge=1, le=16)


@router.post("/compare", status_code=202)
def compare_run(body: CompareIn):
    """把两版都测到（测过的不重跑），出前后对比表。结果在任务的 result 里。"""
    _guard(lambda: config.check_route(body.route))
    for version in (body.base, body.new):
        _guard(lambda version=version: prompts.get(PROMPT_NAME, version))

    def work(task):
        return compare.run_compare(
            body.base, body.new, route=body.route, thinking=body.thinking, rerun_base=body.rerun_base,
            concurrency=body.concurrency,
            progress=lambda stage, done, total: task.progress(
                stage=stage.replace("gold", "金标").replace("silver", "银标"), done=done, total=total))

    return {"job_id": jobs.start("compare", body.model_dump(), work)}


# ---- 第 6 课：选型对比 ----

class SelectionIn(BaseModel):
    prompt_version: str = Field(min_length=1, max_length=40)
    candidates: list[str] = Field(min_length=1, max_length=12)
    runs: int = Field(3, ge=1, le=5)
    silver_limit: int = Field(50, ge=0, le=500)  # 银标跑前多少份；0 表示不跑银标
    fresh: bool = False  # 同样参数跑完过也从头真跑一次
    concurrency: int = Field(4, ge=1, le=16)


def _weights(effect, cost, latency, stability):
    return {"effect": effect, "cost": cost, "latency": latency, "stability": stability}


@router.get("/selection")
def selection_read(selection_id: int | None = None, effect: float = Query(50, ge=0, le=100),
                   cost: float = Query(20, ge=0, le=100), latency: float = Query(10, ge=0, le=100),
                   stability: float = Query(20, ge=0, le=100)):
    """最新一次（或指定的一次）选型，按给的权重排序。调权重只是重新排序，不重跑。"""
    return {"selection": selection.read(selection_id, weights=_weights(effect, cost, latency, stability)),
            "candidates": list(config.CANDIDATES), "default_weights": selection.DEFAULT_WEIGHTS,
            "weight_labels": selection.WEIGHT_LABELS, "silver_note": selection.SILVER_NOTE}


@router.post("/selection", status_code=202)
def selection_run(body: SelectionIn):
    """一键各跑 N 遍。返回任务编号。"""
    _guard(lambda: prompts.get(PROMPT_NAME, body.prompt_version))
    unknown = [key for key in body.candidates if key not in config.CANDIDATE]
    if unknown:
        raise HTTPException(422, f"没有这个候选：{'、'.join(unknown)}")

    def work(task):
        return selection.run_selection(
            body.prompt_version, candidates=body.candidates, runs=body.runs, silver_limit=body.silver_limit,
            concurrency=body.concurrency, fresh=body.fresh,
            progress=lambda stage, done, total: task.progress(stage=stage, done=done, total=total))

    with db.connect() as conn:
        gold_docs = conn.execute("SELECT count(*) AS n FROM eval_set_items WHERE set_name = 'gold'").fetchone()["n"]
        silver_docs = min(body.silver_limit, conn.execute(
            "SELECT count(*) AS n FROM eval_silver WHERE split = 'daily'").fetchone()["n"])
        per_candidate = gold_docs * body.runs + silver_docs
        estimates = []
        for key in body.candidates:
            candidate = config.CANDIDATE[key]
            found = runner.estimate(per_candidate, route=candidate["route"], thinking=candidate["thinking"],
                                    prompt_version=body.prompt_version, concurrency=body.concurrency, conn=conn)
            estimates.append({"key": key, "label": candidate["label"], "calls": per_candidate, "estimate": found})
    return {"job_id": jobs.start("selection", body.model_dump(), work), "estimates": estimates}
