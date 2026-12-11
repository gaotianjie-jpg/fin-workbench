"""事件雷达和字段字典的接口：字典版本、提示词配哪版字典、按条件查回购公告和已抽出的事件、同一轮回购的各个版本。"""

from datetime import date
from typing import Annotated

import psycopg
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from backend.catalog.api import SHANGHAI_DAY, like_pattern
from backend.common import db
from backend.common.context import Context
from backend.pit import chains

from . import dictionary as dictionaries

router = APIRouter()
SPLIT = dictionaries.SEPARATOR
EVENT_COLUMNS = """
    e.id AS event_id, e.first_plan_date, e.revision, e.stage, e.purpose, e.funding_source,
    e.amount_lower, e.amount_upper, e.price_cap, e.repurchased_amount, e.prompt_version, e.model
"""
# 一份公告可能用不同提示词版本、不同模型各抽过一次，雷达上每份公告只显示最新入库的那一行。
LATEST = """
    SELECT DISTINCT ON (announcement_id) * FROM fn_buyback_events_as_of(app_as_of())
    ORDER BY announcement_id, id DESC
"""


def _dictionary(call):
    try:
        return call()
    except dictionaries.DictionaryUnavailable as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc


@router.get("/buyback/dictionaries")
def dictionary_list():
    """字段字典的全部版本（新的在前）、建议初稿，以及各版提示词配的是哪版字典。"""
    items = dictionaries.versions()
    return {
        "versions": [item.as_dict() for item in items],
        "suggested": dictionaries.BUILTIN[dictionaries.SUGGESTED].spec,
        "latest": items[0].version, "base": dictionaries.BASE,
        "bindings": dictionaries.bindings(),
    }


@router.get("/buyback/dictionaries/{version}")
def dictionary_read(version: str):
    return _dictionary(lambda: dictionaries.get(version)).as_dict()


class DictionaryIn(BaseModel):
    spec: dict
    note: str | None = Field(None, max_length=500)


@router.post("/buyback/dictionaries", status_code=201)
def dictionary_save(body: DictionaryIn, ctx: Context):
    return _dictionary(lambda: dictionaries.save(body.spec, note=body.note, role=ctx.role)).as_dict()


class BindingIn(BaseModel):
    prompt_version: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$")
    dictionary_version: str = Field(max_length=40)


@router.post("/buyback/prompt-dictionary", status_code=201)
def bind(body: BindingIn, ctx: Context):
    """记下这版提示词是照着哪版字典写的。之后用这版提示词抽取，不指定字典时就按它核对。"""
    _dictionary(lambda: dictionaries.bind(body.prompt_version, body.dictionary_version, role=ctx.role))
    return {"prompt_version": body.prompt_version, "dictionary_version": body.dictionary_version}


def industries(ctx):
    """各证券最新的申万一级行业：{证券代码: 行业}。行情表由别的工作流灌数，没数据时返回空。"""
    try:
        with db.session(ctx, identity="analyst") as conn:
            rows = conn.execute("""
                SELECT DISTINCT ON (security_code) security_code, sw_level1_industry
                FROM pit_daily_market WHERE available_at <= app_as_of()
                ORDER BY security_code, trade_date DESC
            """).fetchall()
    except (psycopg.Error, KeyError):
        return {}
    return {row["security_code"]: row["sw_level1_industry"] for row in rows}


@router.get("/buyback/radar/facets")
def facets(ctx: Context):
    """筛选条件里能选什么：已抽出的事件里出现过的阶段、资金来源，以及行业（有数据才给）。"""
    with db.session(ctx) as conn:
        rows = conn.execute(f"""
            WITH latest AS ({LATEST})
            SELECT 'stage' AS facet, value, count(*) AS n
            FROM latest, unnest(string_to_array(stage, %(split)s)) AS value GROUP BY value
            UNION ALL
            SELECT 'funding_source', value, count(*)
            FROM latest, unnest(string_to_array(funding_source, %(split)s)) AS value GROUP BY value
            ORDER BY facet, n DESC, value
        """, {"split": SPLIT}).fetchall()
        events = conn.execute(f"SELECT count(*) AS n FROM ({LATEST}) latest").fetchone()["n"]
    by_code = industries(ctx)
    return {
        "events": events,
        "stages": [{"value": r["value"], "count": r["n"]} for r in rows if r["facet"] == "stage"][:60],
        "funding_sources": [{"value": r["value"], "count": r["n"]} for r in rows
                            if r["facet"] == "funding_source"][:60],
        "industries": sorted(set(by_code.values())),
    }


@router.get("/buyback/radar")
def radar(
    ctx: Context,
    limit: int = Query(30, ge=1, le=100),
    offset: int = Query(0, ge=0),
    stage: str | None = Query(None, max_length=60, description="阶段，等于这个值"),
    funding_source: str | None = Query(None, max_length=60, description="资金来源，含这个值"),
    amount_min: float | None = Query(None, ge=0, description="金额上限不低于多少万元"),
    amount_max: float | None = Query(None, ge=0, description="金额上限不高于多少万元"),
    start: Annotated[date | None, Query(description="挂网日期起（上海，含）")] = None,
    end: Annotated[date | None, Query(description="挂网日期止（上海，含）")] = None,
    security_code: str | None = Query(None, max_length=20, description="证券代码，六位数字或带后缀"),
    q: str | None = Query(None, max_length=100, description="标题关键词"),
    extracted: bool | None = Query(None, description="只看已抽出事件的（true）或还没抽的（false）"),
    has_original: bool | None = Query(None, description="是否已有原件"),
    industry: str | None = Query(None, max_length=40, description="申万一级行业；行情数据就位后才有效"),
):
    """回购公告连同已抽出的事件。按阶段、资金来源、金额筛时只剩已抽出事件的公告。回放时只给当时能看到的。"""
    where = ["a.topic = 'share_buyback'", "(NOT app_is_replay() OR a.available_at <= app_as_of())"]
    values = {"limit": limit + 1, "offset": offset, "split": SPLIT}
    if stage:
        where.append("%(stage)s = ANY(string_to_array(e.stage, %(split)s))")
        values["stage"] = stage
    if funding_source:
        where.append("%(funding)s = ANY(string_to_array(e.funding_source, %(split)s))")
        values["funding"] = funding_source
    if amount_min is not None:
        where.append("e.amount_upper >= %(amount_min)s")
        values["amount_min"] = amount_min * 10000
    if amount_max is not None:
        where.append("e.amount_upper <= %(amount_max)s")
        values["amount_max"] = amount_max * 10000
    if start:
        where.append(f"{SHANGHAI_DAY.replace('announced_at', 'a.announced_at')} >= %(start)s")
        values["start"] = start
    if end:
        where.append(f"{SHANGHAI_DAY.replace('announced_at', 'a.announced_at')} <= %(end)s")
        values["end"] = end
    if security_code and security_code.strip():
        code = security_code.strip().upper()
        where.append("(a.security_code = %(code)s OR a.security_code LIKE %(code_prefix)s)")
        values.update(code=code, code_prefix=like_pattern(code)[1:-1] + ".%")
    if q and q.strip():
        where.append("a.title ILIKE %(q)s")
        values["q"] = like_pattern(q.strip())
    if extracted is not None:
        where.append("e.id IS NOT NULL" if extracted else "e.id IS NULL")
    if has_original is not None:
        where.append("a.sha256 IS NOT NULL" if has_original else "a.sha256 IS NULL")
    if industry:
        values["codes"] = [code for code, name in industries(ctx).items() if name == industry]
        where.append("a.security_code = ANY(%(codes)s)")
    source = f"""
        FROM raw_announcements a LEFT JOIN ({LATEST}) e USING (announcement_id)
        WHERE {' AND '.join(where)}
    """
    with db.session(ctx) as conn:
        items = conn.execute(f"""
            SELECT a.announcement_id, a.security_code, a.security_name, a.title, a.official_url,
                   a.announced_at AS published_at, a.announcement_time_known, a.available_at,
                   (a.sha256 IS NOT NULL) AS has_original, a.code_needs_review, {EVENT_COLUMNS}
            {source} ORDER BY a.announced_at DESC, a.announcement_id DESC
            LIMIT %(limit)s OFFSET %(offset)s
        """, values).fetchall()
        total = conn.execute(f"SELECT count(*) AS n {source}", values).fetchone()["n"]
    return {"items": items[:limit], "has_more": len(items) > limit, "offset": offset, "total": total}


@router.get("/buyback/announcements/{announcement_id}/events")
def announcement_events(announcement_id: str, ctx: Context, event_id: int | None = None):
    """这份公告已经入库的抽取结果（各提示词版本、各模型），以及它所在那一轮回购的各个版本。

    同一轮按"证券代码 + 首次预案日"认；首次预案日没抽出来的公告自成一轮。
    """
    with db.session(ctx) as conn:
        events = conn.execute("""
            SELECT e.*, coalesce(d.dictionary_version, %s) AS dictionary_version
            FROM fn_buyback_events_as_of(app_as_of()) e
            LEFT JOIN buyback_event_dictionary d ON d.event_id = e.id
            WHERE e.announcement_id = %s ORDER BY e.id DESC
        """, (dictionaries.BASE, announcement_id)).fetchall()
        round_rows = []
        current = next((event for event in events if event["first_plan_date"]), None)
        if event_id is not None:
            # 从回放中的证据链接进入，用该版模型认定的轮次和当时生效的版本表。
            current = next((event for event in events if event["id"] == event_id), None)
            if current is None:
                raise HTTPException(404, "找不到这份公告的指定抽取版本")
            if current["first_plan_date"]:
                round_rows = chains.history(conn, current["security_code"], current["first_plan_date"])
        elif current:
            round_rows = chains.radar_history(conn, current["security_code"], current["first_plan_date"])
        elif not events and not conn.execute(
            "SELECT 1 FROM lesson_announcements WHERE announcement_id = %s", (announcement_id,),
        ).fetchone():
            raise HTTPException(404, "找不到这份公告，或回放时点还看不到它")
    return {"announcement_id": announcement_id, "events": events, "round": round_rows,
            "first_plan_date": current and current["first_plan_date"]}
