"""实验页的接口：建一组实验、逐次跑、看请求和返回的 JSON、成本单价表。"""

import os

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from backend.common.context import Context
from backend.extraction import load_announcement

from . import pricing, service

router = APIRouter()
ROUTES = [
    {"route": "buyback", "label": "千问 3.7 Plus（主力）"},
    {"route": "buyback-deepseek", "label": "DeepSeek V4 Pro（第二家）"},
    {"route": "qwen-max", "label": "千问 3.8 Max"},
    {"route": "qwen-flash", "label": "千问 3.8 Flash"},
    {"route": "deepseek-flash", "label": "DeepSeek V4.1 Flash"},
]


def _lab(call):
    try:
        return call()
    except service.LabError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc


@router.get("/lab/config")
def config():
    """实验页要的固定信息：可选路由、追踪工具的地址。"""
    return {"routes": ROUTES,
            "phoenix_url": os.getenv("PHOENIX_PUBLIC_URL", "http://localhost:6006").rstrip("/")}


@router.get("/lab/random-announcement")
def random_announcement(ctx: Context):
    rows = service.random_announcements(ctx, 1)
    if not rows:
        raise HTTPException(404, "库里还没有带原件的回购公告")
    return rows[0]


class BatchIn(BaseModel):
    kind: str = Field("repeat", pattern="^(repeat|burst|spot)$")
    announcement_id: str | None = Field(None, max_length=64)
    n: int = Field(3, ge=1, le=20)
    prompt_version: str = Field("v1", max_length=40)
    dictionary_version: str | None = Field(None, max_length=40)
    route: str = Field("buyback", max_length=80)
    thinking: bool = False
    temperature: float | None = Field(None, ge=0, le=2)
    stream: bool = True
    save: bool = False


@router.post("/lab/batches", status_code=201)
def create_batch(body: BatchIn, ctx: Context):
    params = body.model_dump(exclude={"kind"})
    if body.kind == "repeat":
        if not body.announcement_id:
            raise HTTPException(422, "请先选一份回购公告")
        item = load_announcement(body.announcement_id)
        if item is None:
            raise HTTPException(404, "找不到这份公告")
        if not item["sha256"]:
            raise HTTPException(409, "这份公告还没有归档原件，换一份")
        params["title"] = f"{item['security_name']}：{item['title']}"
    elif body.kind == "spot":
        rows = service.random_announcements(ctx, body.n)
        if not rows:
            raise HTTPException(404, "库里还没有带原件的回购公告")
        params.update(n=len(rows), announcement_ids=[row["announcement_id"] for row in rows],
                      titles={row["announcement_id"]: f"{row['security_name']}：{row['title']}"
                              for row in rows})
        del params["announcement_id"]
    else:
        params = {"n": body.n, "route": body.route, "stream": False}
    batch_id = _lab(lambda: service.create_batch(body.kind, params, role=ctx.role))
    return _lab(lambda: service.read_batch(batch_id))


@router.get("/lab/batches")
def batches(kind: str = Query("repeat", pattern="^(repeat|burst|spot)$"),
            limit: int = Query(10, ge=1, le=50)):
    return {"items": service.recent_batches(kind, limit)}


@router.get("/lab/batches/{batch_id}")
def batch(batch_id: str):
    return _lab(lambda: service.read_batch(batch_id))


class RunIn(BaseModel):
    seq: int = Field(ge=1, le=20)


@router.post("/lab/batches/{batch_id}/runs")
def run(batch_id: str, body: RunIn, ctx: Context):
    """跑这一组里的第 seq 次。调模型失败（限流、预算用尽、超时）也返回 200，状态写在行里。"""
    return _lab(lambda: service.run_once(batch_id, body.seq, trace_id=ctx.trace_id, as_of=ctx.as_of))


@router.post("/lab/batches/{batch_id}/record")
def record(batch_id: str):
    return {"recorded": _lab(lambda: service.record_effects(batch_id))}


@router.get("/lab/runs/{run_id}")
def run_detail(run_id: int):
    """一次调用的全部内容，包括发给网关的请求和网关返回的原样（密钥已打码）。"""
    return _lab(lambda: service.read_run(run_id))


@router.get("/lab/pricing")
def read_pricing():
    return pricing.current()


@router.post("/lab/pricing")
def save_pricing(body: dict, ctx: Context):
    try:
        return pricing.save(body, role=ctx.role)
    except pricing.BadSettings as exc:
        raise HTTPException(422, str(exc)) from exc
