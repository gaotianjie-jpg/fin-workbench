"""公告目录与单份公告回购抽取的 HTTP 入口。"""

import hashlib
import json
import os
import uuid
from pathlib import Path

import httpx
import pdfplumber
import psycopg
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from backend import dashboard
from backend.buyback import FIELDS, MONEY_FIELDS, verify_extraction
from backend.catalog.pdf_volume import VolumeUnavailable, open_pdf_root, require_pdf_volume
from backend.catalog.rules import announced_time
from backend.catalog.source import Archive, read_archive

app = FastAPI(title="A 股事件投研工作台", version="0.1.0")
app.include_router(dashboard.router)
PROMPT = Path(__file__).resolve().parents[1] / "prompts" / "buyback_extract" / "v1.md"


@app.middleware("http")
async def trace_request(request: Request, call_next):
    request.state.trace_id = uuid.uuid4().hex
    response = await call_next(request)
    response.headers["X-Request-ID"] = request.state.trace_id
    return response


@app.exception_handler(psycopg.Error)
async def database_error(request: Request, exc: psycopg.Error):
    return JSONResponse({"detail": "数据库操作失败"}, status_code=503)


def connection():
    return psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row, connect_timeout=5)


@app.get("/health")
def health():
    return {"status": "ok", "version": app.version}


@app.get("/announcements")
def announcements(limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0)):
    with connection() as conn:
        items = conn.execute(
            """
            SELECT announcement_id, security_code, security_name, exchange, code_needs_review,
                   title, topic, official_url,
                   announced_at AS published_at, announcement_time_known, available_at
            FROM raw_announcements
            ORDER BY announced_at DESC, announcement_id DESC
            LIMIT %s OFFSET %s
            """,
            (limit + 1, offset),
        ).fetchall()
    return {"items": items[:limit], "has_more": len(items) > limit, "offset": offset}


def system_prompt():
    content = PROMPT.read_text(encoding="utf-8").strip()
    if not content or content.startswith("【占位】"):
        raise HTTPException(409, "请先完成第 2 课的回购抽取提示词")
    return content


def archive_pages(item):
    try:
        with open_pdf_root() as root_fd:
            if not item["local_path"] or not item["sha256"]:
                raise HTTPException(409, "此公告尚未归档原件")
            archive = Archive(item["local_path"], item["sha256"])
            year = announced_time(item["announcement_time_ms"]).year
            with read_archive(root_fd, archive, year) as stream:
                return pdf_text(stream, archive.sha256)
    except VolumeUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except (OSError, ValueError) as exc:
        # 读文件时断开挂载也按缺盘报告，盘仍在才报告单个原件不可读。
        try:
            require_pdf_volume()
        except VolumeUnavailable as missing:
            raise HTTPException(503, str(missing)) from missing
        raise HTTPException(409, "无法读取归档原件，请核对外盘上的年份目录和文件") from exc


def pdf_text(stream, sha256):
    try:
        if hashlib.file_digest(stream, "sha256").hexdigest() != sha256:
            raise HTTPException(409, "原件的 SHA-256 与目录记录不一致")
        stream.seek(0)
        with pdfplumber.open(stream) as pdf:
            pages = [page.extract_text() or "" for page in pdf.pages]
    except (HTTPException, OSError):
        raise
    except Exception as exc:
        # 截断、加密或损坏的原件可能触发底层解析库的不同异常。
        raise HTTPException(422, "原件无法解析成带页码的文本") from exc
    if not any(page.strip() for page in pages):
        raise HTTPException(422, "原件没有可抽取的文本")
    return pages


def call_gateway(prompt, pages, trace_id):
    model = os.getenv("BUYBACK_MODEL", "buyback")
    url = os.environ["LITELLM_BASE_URL"].rstrip("/") + "/chat/completions"
    key = os.getenv("LITELLM_API_KEY", "").strip()
    if not key:
        raise HTTPException(503, "请先为抽取服务配置网关虚拟密钥")
    headers = {
        "Authorization": "Bearer " + key,
        "X-Request-ID": trace_id,
        "traceparent": f"00-{trace_id}-{uuid.uuid4().hex[:16]}-01",
    }
    source = {
        "输出字段": list(FIELDS),
        "有值时的字段格式": {"value": "原文中的字段值", "quote": "所在页的原句", "page": 1},
        "原文未写时的字段值": None,
        "原件": [{"page": i, "text": page} for i, page in enumerate(pages, 1)],
    }
    messages = [
        {"role": "system", "content": prompt},
        {"role": "user", "content": json.dumps(source, ensure_ascii=False)},
    ]
    try:
        response = httpx.post(
            url,
            headers=headers,
            json={
                "model": model,
                "messages": messages,
                "response_format": {"type": "json_object"},
            },
            trust_env=False,
            timeout=120.0,
        )
        if response.status_code == 429:
            raise HTTPException(429, "模型网关限流或预算已用尽")
        response.raise_for_status()
        envelope = response.json()
        actual_model = envelope["model"]
        if not isinstance(actual_model, str) or not actual_model.strip():
            raise ValueError("网关未返回模型标识")
        fields = json.loads(envelope["choices"][0]["message"]["content"])
    except httpx.TimeoutException as exc:
        raise HTTPException(504, "模型网关超时") from exc
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
        raise HTTPException(502, "模型网关调用失败或返回格式错误") from exc
    return actual_model, fields


@app.post("/announcements/{announcement_id}/extract")
def extract(announcement_id: str, request: Request):
    with connection() as conn:
        item = conn.execute(
            """
            SELECT announcement_id, security_code, code_needs_review, topic, local_path, sha256, announcement_time_ms
            FROM raw_announcements WHERE announcement_id = %s
            """,
            (announcement_id,),
        ).fetchone()
    if item is None:
        raise HTTPException(404, "找不到这份公告")
    if item["topic"] != "share_buyback":
        raise HTTPException(422, "这份公告未进入回购主题")
    if item["code_needs_review"]:
        raise HTTPException(409, "证券代码待核实，确认交易所后可抽取回购事件")
    try:
        require_pdf_volume()
    except VolumeUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    prompt = system_prompt()
    pages = archive_pages(item)
    model, result = call_gateway(prompt, pages, request.state.trace_id)
    try:
        values, evidence = verify_extraction(pages, result)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc

    record = {
        **values,
        "announcement_id": announcement_id,
        "security_code": item["security_code"],
        "model": model,
        "evidence": Jsonb(evidence),
    }
    with connection() as conn:
        row = conn.execute(
            """
            INSERT INTO pit_buyback_events
              (announcement_id, security_code, first_plan_date, stage, purpose, funding_source,
               amount_lower, amount_upper, price_cap, repurchased_amount, prompt_version,
               model, evidence)
            VALUES (%(announcement_id)s, %(security_code)s, %(first_plan_date)s, %(stage)s,
                    %(purpose)s, %(funding_source)s, %(amount_lower)s, %(amount_upper)s,
                    %(price_cap)s, %(repurchased_amount)s, 'v1', %(model)s, %(evidence)s)
            ON CONFLICT DO NOTHING RETURNING id
            """,
            record,
        ).fetchone()
    # 返回本次核对结果；同一公告、提示词版本和模型的重复运行不会覆盖入库值。
    rendered = dict(values)
    for field in MONEY_FIELDS:
        if values[field] is not None:
            rendered[field] = format(values[field], "f")
    return {
        "announcement_id": announcement_id,
        "inserted": row is not None,
        "inserted_id": row["id"] if row else None,
        "prompt_version": "v1",
        "model": model,
        "fields": rendered,
        "evidence": evidence,
    }
