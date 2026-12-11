"""回购抽取服务：读原件、调模型、逐字段核对、按需入库，结果连同核对不通过的原因一起返回。"""

import json
import os
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from psycopg.types.json import Jsonb

from backend.buyback import FIELDS
from backend.catalog.pdf_volume import VolumeUnavailable, require_pdf_volume
from backend.common import db, llm, prompts
from backend.common.prompts import PromptUnavailable

from . import dictionary as dictionaries
from .pages import OriginalUnavailable, load_announcement, read_pages

PROMPT_NAME = "buyback_extract"
INSERT = """
    INSERT INTO pit_buyback_events
      (announcement_id, security_code, first_plan_date, stage, purpose, funding_source,
       amount_lower, amount_upper, price_cap, repurchased_amount, prompt_version, model, evidence)
    VALUES (%(announcement_id)s, %(security_code)s, %(first_plan_date)s, %(stage)s,
            %(purpose)s, %(funding_source)s, %(amount_lower)s, %(amount_upper)s,
            %(price_cap)s, %(repurchased_amount)s, %(prompt_version)s, %(model)s, %(evidence)s)
    ON CONFLICT DO NOTHING RETURNING id
"""
# 应用账号不能直接读事件表，库里已有的那一行通过这个函数取（迁移 0007）。
STORED = "SELECT * FROM fn_buyback_event_stored(%s, %s, %s)"
EVENT_DICTIONARY = "INSERT INTO buyback_event_dictionary (event_id, dictionary_version) VALUES (%s, %s)"
NO_MODEL = "网关没有返回实际模型，结果没有入库"


class ExtractionUnavailable(Exception):
    """没法开始抽取（公告不存在、不是回购、没原件、提示词还是占位等）。"""

    def __init__(self, status_code, detail):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


@dataclass
class ExtractionResult:
    announcement_id: str
    prompt_version: str
    route: str
    model: str | None  # 网关实际转给的模型；网关没说就是 None，不拿路由名顶替
    verified: bool  # 全部字段核对通过
    raw_verified: bool  # 不做对齐、按模型原样核对是否全过
    values: dict  # 换算后的值：金额是 Decimal（元），日期是 date，文本是原文
    evidence: dict  # 逐字段：value 原文值、page 页码、quote 原句、verified、不通过时的 reason
    problems: dict = field(default_factory=dict)  # 字段名 -> 不通过的原因
    errors: list = field(default_factory=list)  # 不属于单个字段的问题
    aligned: list = field(default_factory=list)  # 原句或字段值被程序对回原文写法的字段
    reasons: list = field(default_factory=list)  # 全部原因，按发现的先后
    saved: bool = False  # 调用方是否要求入库
    inserted: bool = False
    inserted_id: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    reasoning_tokens: int | None = None
    cost_usd: Decimal | None = None
    ttft_ms: int | None = None
    total_ms: int = 0
    trace_id: str | None = None
    raw: dict | None = None  # 模型返回的原样 JSON
    # 同一公告、提示词版本、模型此前已入库、这次没有写入时，库里那一行的内容：
    # {"id", "fields"（换算后的值）, "evidence", "differs"（和本次抽取值不一样的字段名）}
    stored: dict | None = None
    save_error: str | None = None  # 要求入库、核对也过了，却没法入库的原因
    dictionary_version: str = dictionaries.BASE  # 按哪版字段字典核对的

    def rendered(self):
        """给接口用的字段值（本次抽取值）：金额转成不带科学计数的字符串，日期转成 ISO。"""
        return _rendered(self.values)

    def as_dict(self):
        return {
            "announcement_id": self.announcement_id, "inserted": self.inserted,
            "inserted_id": self.inserted_id, "prompt_version": self.prompt_version,
            "route": self.route, "model": self.model, "fields": self.rendered(),
            "evidence": self.evidence, "verified": self.verified,
            "raw_verified": self.raw_verified, "problems": self.problems,
            "errors": self.errors, "aligned": self.aligned, "trace_id": self.trace_id,
            "stored": self.stored, "save_error": self.save_error,
            "dictionary_version": self.dictionary_version,
            "usage": {
                "input_tokens": self.input_tokens, "output_tokens": self.output_tokens,
                "reasoning_tokens": self.reasoning_tokens,
                "cost_usd": None if self.cost_usd is None else format(self.cost_usd, "f"),
                "ttft_ms": self.ttft_ms, "total_ms": self.total_ms,
            },
        }


def _rendered(values):
    shown = {}
    for name in FIELDS:
        value = values.get(name)
        if isinstance(value, Decimal):
            value = format(value, "f")
        elif isinstance(value, date):
            value = value.isoformat()
        shown[name] = value
    return shown


def default_route():
    return os.getenv("BUYBACK_MODEL", "buyback")


def build_messages(prompt, pages, dictionary=None):
    """系统提示词加一条用户消息：字段清单、格式约定和带页码的原件全文。

    每页按版面的行给出。核对规则不跨行、不折叠空白，把行界摆明，模型才不会把两行拼成一句。
    """
    source = {
        "输出要求": "只输出一个 JSON 对象，键就是下面的输出字段，不要多也不要少",
        "输出字段": list(FIELDS),
        "有值时的字段格式": {"value": "原文中的字段值", "quote": "所在页某一行里的原句", "page": 1},
        "原文未写时的字段值": None,
        **dictionaries.message_block(dictionary),
        "原件": [{"page": i, "lines": [line for line in page.split("\n") if line.strip()]}
               for i, page in enumerate(pages, 1)],
    }
    return [
        {"role": "system", "content": prompt},
        {"role": "user", "content": json.dumps(source, ensure_ascii=False)},
    ]


def extract_announcement(announcement_id, *, prompt_version="v1", route=None, save=True,
                         trace_id=None, purpose="extract", thinking=False, temperature=None,
                         stream=False, timeout=llm.DEFAULT_TIMEOUT, align=True,
                         as_of=None, dictionary_version=None) -> ExtractionResult:
    """抽一份回购公告。

    as_of 是回放时点（带时区的时刻）：给了就只认当时已经可用的公告，还看不到的按找不到处理；
    缺省不限制，批处理用。HTTP 接口会把请求的回放时点传进来。

    核对不通过也返回结果（verified=False，problems 里是原因），不抛异常。
    save=True 时核对全过的才入库；同一公告、提示词版本、模型只入库一次。
    align=True 时，核对前先把只在空格和换行上走样的原句对回原文写法（见 align.py）；
    要看模型原样的通过率就传 align=False。
    开始不了抛 ExtractionUnavailable；调模型失败抛 llm.LLMError。
    """
    item = load_announcement(announcement_id)
    if item is None or (as_of is not None and item["available_at"] > as_of):
        # 回放时"还看不到"和"不存在"给同一个答复，不泄露这份公告将来会有。
        raise ExtractionUnavailable(
            404, "找不到这份公告" + ("，或回放时点还看不到它" if as_of is not None else ""))
    if item["topic"] != "share_buyback":
        raise ExtractionUnavailable(422, "这份公告未进入回购主题")
    if item["code_needs_review"]:
        raise ExtractionUnavailable(409, "证券代码待核实，确认交易所后可抽取回购事件")
    try:
        require_pdf_volume()
    except VolumeUnavailable as exc:
        raise ExtractionUnavailable(503, str(exc)) from exc
    try:
        prompt = prompts.get(PROMPT_NAME, prompt_version).body
        # 不指定字典，就用这版提示词配的那一版（没配过的是 v0：三格抄原文）。
        dictionary = (dictionaries.get(dictionary_version) if dictionary_version
                      else dictionaries.for_prompt(prompt_version))
        pages = read_pages(item)
    except (PromptUnavailable, OriginalUnavailable, dictionaries.DictionaryUnavailable) as exc:
        raise ExtractionUnavailable(exc.status_code, exc.detail) from exc
    return extract_pages(
        pages, prompt, announcement_id=announcement_id, security_code=item["security_code"],
        prompt_version=prompt_version, route=route, save=save, trace_id=trace_id, purpose=purpose,
        thinking=thinking, temperature=temperature, stream=stream, timeout=timeout, align=align,
        dictionary=dictionary,
    )


def extract_pages(pages, prompt, *, announcement_id, security_code=None, prompt_version,
                  route=None, save=False, trace_id=None, purpose="extract", thinking=False,
                  temperature=None, stream=False, timeout=llm.DEFAULT_TIMEOUT,
                  align=True, dictionary=None) -> ExtractionResult:
    """对已经读好的页文字抽取。评测换提示词、换解析器时直接调这个，不必重读原件。

    dictionary 是 backend.extraction.dictionary.Dictionary；不给就是 v0（三格抄原文）。
    """
    route = route or default_route()
    answer = llm.chat(
        build_messages(prompt, pages, dictionary), route=route, purpose=purpose, json_mode=True,
        thinking=thinking, temperature=temperature, stream=stream, timeout=timeout,
        trace_id=trace_id,
    )
    result = verify_response(
        pages, answer.data, announcement_id=announcement_id, security_code=security_code,
        prompt_version=prompt_version, route=route, model=answer.model, dictionary=dictionary,
        align=align, save=save,
    )
    result.input_tokens = answer.input_tokens
    result.output_tokens = answer.output_tokens
    result.reasoning_tokens = answer.reasoning_tokens
    result.cost_usd = answer.cost_usd
    result.ttft_ms = answer.ttft_ms
    result.total_ms = answer.total_ms
    result.trace_id = answer.trace_id
    return result


def verify_response(pages, raw, *, announcement_id, security_code, prompt_version, route,
                    model, dictionary=None, align=True, save=False) -> ExtractionResult:
    """按同一字典和原件核对模型的原始回答，可用于实时抽取和已归档回答的重核入库。"""
    response, changed = (dictionaries.align(pages, raw, dictionary) if align
                         else (raw, set()))
    checked = dictionaries.check(pages, response, dictionary)
    raw_verified = (checked.passed if not changed
                    else dictionaries.check(pages, raw, dictionary).passed)
    for name in changed:
        checked.evidence[name]["aligned"] = True
    result = ExtractionResult(
        announcement_id=announcement_id, prompt_version=prompt_version, route=route,
        model=model, verified=checked.passed, raw_verified=raw_verified,
        values=checked.values,
        evidence=checked.evidence, problems=checked.problems, errors=checked.errors,
        reasons=checked.reasons, aligned=sorted(changed), saved=save,
        raw=raw if isinstance(raw, dict) else None,
        dictionary_version=dictionary.version if dictionary else dictionaries.BASE,
    )
    if save and checked.passed and not result.model:
        # "哪款模型抽的"是事件表的关键信息，拿不到就不入库，也不拿路由名顶替。
        result.save_error = NO_MODEL
    elif save and checked.passed:
        if security_code is None:
            raise ValueError("入库需要 security_code")
        with db.connect() as conn:
            row = save_checked(conn, checked, announcement_id=announcement_id, security_code=security_code,
                               prompt_version=prompt_version, model=result.model,
                               dictionary_version=result.dictionary_version)
            # 同一公告、提示词版本和模型的重复运行不会覆盖入库值；把库里那一行读出来另外给。
            existing = None if row else conn.execute(
                STORED, (announcement_id, prompt_version, result.model)).fetchone()
        result.inserted = row is not None
        result.inserted_id = row["id"] if row else None
        if existing:
            result.stored = {
                "id": existing["id"], "fields": _rendered(existing), "evidence": existing["evidence"],
                "differs": [name for name in FIELDS if existing.get(name) != checked.values[name]],
            }
    return result


def save_checked(conn, checked, *, announcement_id, security_code, prompt_version, model,
                 dictionary_version):
    """持久化已核对的事件及字典版本。课前重放冻结回答与实时抽取共用这一入口。"""
    if not checked.passed or not model:
        raise ValueError("入库需要全部字段通过核对并有实际模型名")
    row = conn.execute(INSERT, {
        **checked.values, "announcement_id": announcement_id, "security_code": security_code,
        "prompt_version": prompt_version, "model": model, "evidence": Jsonb(checked.evidence),
    }).fetchone()
    if row and dictionary_version != dictionaries.BASE:
        conn.execute(EVENT_DICTIONARY, (row["id"], dictionary_version))
    return row
