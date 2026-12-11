"""回购字段字典的版本：阶段、用途、资金来源三格是抄原文用词，还是只能从给定选项里选。

- v0 是底座原来的行为：三格都抄原文，值必须逐字出现在原句里。
- ref-options 是备课用的选项版，也是网页上"字段字典"页的建议初稿。
- 学员在网页上保存的版本存在 buyback_dictionaries 表（只增），依次叫 v1、v2……

选项版的核对规则：值必须在这版字典的选项里（多选的每一个都要在）；原句仍然必须逐字出现在
所填的那一页；值不要求出现在原句里（选项名不一定是原文用词）。金额和日期不归字典管，
照旧走 backend.buyback 的规则。入库时多选的值按选项先后用"；"连成一段文字。
选项字段通过核对的证据带原句在页文字里的位置 quote_start、quote_end（口径和金额、日期的
一样：相对该页原始文字，UTF-16 码元，含头不含尾）；值不在原文里，所以没有 value_start、value_end。

哪版提示词配哪版字典记在 buyback_prompt_dictionary（只增，最新一行生效）。抽取时不指定字典，
就用提示词配的那一版；没配过的按 v0。
"""

import copy
import os
from dataclasses import dataclass
from datetime import datetime

import psycopg
from psycopg.types.json import Jsonb

from backend.buyback import FIELDS, TEXT_FIELDS, Checked, _shown, check_extraction
from backend.common import db
from backend.evidence import locate

from .align import align_response

SEPARATOR = "；"
BASE = "v0"
SUGGESTED = "ref-options"
NUMBERED_PREFIX = "v"
# 仓库里自带的提示词各配哪版字典。
BUILTIN_BINDINGS = {"ref": BASE, "ref-options": SUGGESTED}

LABELS = {
    "first_plan_date": "首次预案日", "stage": "阶段", "purpose": "用途", "funding_source": "资金来源",
    "amount_lower": "回购金额下限", "amount_upper": "回购金额上限", "price_cap": "回购价格上限",
    "repurchased_amount": "已回购金额",
}
KINDS = {"first_plan_date": "date", "amount_lower": "money", "amount_upper": "money",
         "price_cap": "price", "repurchased_amount": "money"}
DEFINITIONS = {
    "first_plan_date": "董事会首次审议通过本轮回购方案的日期，照抄原文写法。披露日、股东大会日、实施日都不算。",
    "stage": "这份公告处在回购的哪一步。",
    "purpose": "回购的股份打算用来做什么。",
    "funding_source": "回购的钱从哪来。",
    "amount_lower": "方案写明的回购资金总额下限，照抄数字和单位。只写了上限的留空，不填 0。",
    "amount_upper": "方案写明的回购资金总额上限，照抄数字和单位。",
    "price_cap": "方案的每股价格上限；因分红等调整过的，取本公告写明的调整后的值。",
    "repurchased_amount": "只取“截至某日累计支付的总金额”那一句里的金额，不取方案上下限。",
}
SUGGESTED_CHOICES = {
    "stage": (False, ["提议", "预案", "股东大会决议", "回购报告书", "首次回购", "进展", "完成", "终止",
                      "方案调整", "更正", "股权激励回购注销", "其他"]),
    "purpose": (True, ["员工持股计划或股权激励", "转换可转债", "维护公司价值及股东权益",
                       "注销并减少注册资本", "其他"]),
    "funding_source": (True, ["自有资金", "自筹资金", "回购专项贷款", "募集资金", "其他"]),
}


class DictionaryUnavailable(Exception):
    def __init__(self, status_code, detail):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


@dataclass(frozen=True)
class Dictionary:
    version: str
    spec: dict  # {"fields": {字段名: {label, kind, definition, [options, multiple]}}}
    source: str = "builtin"  # builtin 或 db
    note: str | None = None
    created_at: datetime | None = None

    def choices(self):
        """只能从选项里选的字段：{字段名: {"options": [...], "multiple": 是否可多选}}。"""
        return {name: {"options": field["options"], "multiple": bool(field.get("multiple"))}
                for name, field in self.spec["fields"].items() if field.get("kind") == "choice"}

    def as_dict(self):
        return {"version": self.version, "spec": self.spec, "source": self.source, "note": self.note,
                "created_at": self.created_at}


def _base_spec(choices=None):
    fields = {}
    for name in FIELDS:
        field = {"label": LABELS[name], "kind": KINDS.get(name, "text"), "definition": DEFINITIONS[name]}
        if choices and name in choices:
            multiple, options = choices[name]
            field.update(kind="choice", options=list(options), multiple=multiple)
        fields[name] = field
    return {"fields": fields}


BUILTIN = {
    BASE: Dictionary(BASE, _base_spec(), note="底座原样：阶段、用途、资金来源抄原文用词"),
    SUGGESTED: Dictionary(SUGGESTED, _base_spec(SUGGESTED_CHOICES), note="备课参考：三格改成固定选项（建议初稿）"),
}


def validate(spec):
    """把网页交来的字典整理成规范的样子；不合要求抛 DictionaryUnavailable(422)。

    八个字段一个不能少、不能多。金额和日期四五格的类型固定；阶段、用途、资金来源可以是
    text（抄原文）或 choice（固定选项，2 到 30 个，不重复，不含分号）。
    """
    fields = spec.get("fields") if isinstance(spec, dict) else None
    if not isinstance(fields, dict) or set(fields) != set(FIELDS):
        raise DictionaryUnavailable(422, "字典要正好包含八个字段")
    cleaned = {}
    for name in FIELDS:
        given = fields[name] if isinstance(fields[name], dict) else {}
        field = {"label": LABELS[name], "kind": KINDS.get(name, "text"),
                 "definition": str(given.get("definition") or "").strip()[:500]}
        if name in TEXT_FIELDS and given.get("kind") == "choice":
            raw = given.get("options")
            options = [str(option).strip() for option in raw] if isinstance(raw, list) else []
            if any(not option or len(option) > 30 or SEPARATOR in option or ";" in option for option in options):
                raise DictionaryUnavailable(422, f"{LABELS[name]}的选项不能为空、不能超过 30 个字、不能带分号")
            if len(set(options)) != len(options):
                raise DictionaryUnavailable(422, f"{LABELS[name]}的选项有重复")
            if not 2 <= len(options) <= 30:
                raise DictionaryUnavailable(422, f"{LABELS[name]}要有 2 到 30 个选项")
            field.update(kind="choice", options=options, multiple=bool(given.get("multiple")))
        cleaned[name] = field
    return {"fields": cleaned}


def _from_row(row):
    # jsonb 不保留键的先后，读出来按八个字段的固定顺序排好。
    fields = row["spec"]["fields"]
    return Dictionary(source="db", **{**row, "spec": {"fields": {name: fields[name] for name in FIELDS}}})


def _run(conn, call):
    if conn is not None:
        return call(conn)
    with db.connect() as own:
        return call(own)


def get(version, *, conn=None) -> Dictionary:
    if version in BUILTIN:
        return BUILTIN[version]
    row = _run(conn, lambda c: c.execute(
        "SELECT version, spec, note, created_at FROM buyback_dictionaries WHERE version = %s",
        (str(version),)).fetchone())
    if row is None:
        raise DictionaryUnavailable(404, f"找不到字段字典的版本 {version}")
    return _from_row(row)


def versions(*, conn=None):
    """全部版本，新的在前；自带的两版排在最后。"""
    rows = _run(conn, lambda c: c.execute(
        "SELECT version, spec, note, created_at FROM buyback_dictionaries ORDER BY id DESC").fetchall())
    return [_from_row(row) for row in rows] + [BUILTIN[SUGGESTED], BUILTIN[BASE]]


def save(spec, *, note=None, role="research", conn=None) -> Dictionary:
    """存成一个新版本，版本号顺着 v1、v2 往下排。"""
    cleaned = validate(spec)

    def write(c):
        taken = [row["version"] for row in c.execute("SELECT version FROM buyback_dictionaries")]
        numbers = [int(v[1:]) for v in taken if v.startswith(NUMBERED_PREFIX) and v[1:].isdigit()]
        label = f"{NUMBERED_PREFIX}{max(numbers, default=0) + 1}"
        try:
            with c.transaction():
                row = c.execute("""
                    INSERT INTO buyback_dictionaries (version, spec, note, role_code)
                    VALUES (%s, %s, %s, %s) RETURNING version, spec, note, created_at
                """, (label, Jsonb(cleaned), note, role)).fetchone()
        except psycopg.errors.UniqueViolation:
            raise DictionaryUnavailable(409, "有人同时保存了字典，请再点一次保存") from None
        return _from_row(row)

    return _run(conn, write)


def bindings(*, conn=None):
    """各版提示词配的字典：{提示词版本: 字典版本}。库里配过的盖住自带的。"""
    rows = _run(conn, lambda c: c.execute("""
        SELECT DISTINCT ON (prompt_version) prompt_version, dictionary_version
        FROM buyback_prompt_dictionary ORDER BY prompt_version, id DESC
    """).fetchall())
    return {**BUILTIN_BINDINGS, **{row["prompt_version"]: row["dictionary_version"] for row in rows}}


def bind(prompt_version, dictionary_version, *, role="research", conn=None):
    get(dictionary_version, conn=conn)  # 不存在的字典不让配
    _run(conn, lambda c: c.execute("""
        INSERT INTO buyback_prompt_dictionary (prompt_version, dictionary_version, role_code)
        VALUES (%s, %s, %s)
    """, (prompt_version, dictionary_version, role)))


def for_prompt(prompt_version, *, conn=None) -> Dictionary:
    """这版提示词配的字典；没配过的按 v0。

    没配数据库连接串时（离线测试、不连库的脚本）只认仓库自带的那两对，不去查库。
    """
    builtin = BUILTIN_BINDINGS.get(prompt_version, BASE)
    if conn is None and not os.getenv("DATABASE_URL"):
        return get(builtin)
    row = _run(conn, lambda c: c.execute("""
        SELECT dictionary_version FROM buyback_prompt_dictionary WHERE prompt_version = %s
        ORDER BY id DESC LIMIT 1
    """, (prompt_version,)).fetchone())
    return get(row["dictionary_version"] if row else builtin, conn=conn)


def message_block(dictionary):
    """拼进用户消息的那一段：哪几格只能从选项里选、选项是什么、怎么填。没有选项字段返回空字典。"""
    choices = dictionary.choices() if dictionary else {}
    if not choices:
        return {}
    return {
        "只能从给定选项里选的字段": {
            name: {"选项": item["options"], "可以多选": item["multiple"]} for name, item in choices.items()},
        "选项字段的格式": {
            "value": "选项原样，一个字不改；可以多选的字段填选项的数组，如 [\"选项甲\", \"选项乙\"]",
            "quote": "能说明为什么这样选的原句，从所在页原样照抄",
            "page": 1,
        },
    }


def _locate_quote(pages, name, item, layout=False):
    """在所填的那一页里找原句，返回带位置的 {page, quote, quote_start, quote_end}；找不到返回 None。

    用的是底座定位证据的同一个函数（backend.evidence.locate）：把原句自己当作"值"交给它，
    拿回原句在页文字里的原样写法和位置。layout=True 时容忍版面空白上的差异。
    """
    if not isinstance(item, dict) or set(item) != {"value", "page", "quote"}:
        return None
    probe = {"value": item["quote"], "page": item["page"], "quote": item["quote"]}
    found, _ = locate(pages, name, probe, None, layout)
    if found is None:
        return None
    return {key: found[key] for key in ("page", "quote", "quote_start", "quote_end")}


def _choice_problem(pages, name, item, choice, version):
    """核对一个选项字段，返回（不通过的原因，规范后的选项列表，原句的位置）。"""
    if not isinstance(item, dict) or set(item) != {"value", "page", "quote"}:
        return f"{name} 缺少字段值、页码或原句", None, None
    where = _locate_quote(pages, name, item)
    if where is None:
        return f"{name} 的原句未在指定页找到", None, None
    value = item["value"]
    picked = [value] if isinstance(value, str) else value
    if not isinstance(picked, list) or not picked or not all(isinstance(one, str) for one in picked):
        return f"{name} 的值要填选项" + ("（可多选时填数组）" if choice["multiple"] else ""), None, None
    unknown = [one for one in picked if one not in choice["options"]]
    if unknown:
        return f"{name} 的值“{unknown[0][:30]}”不在字典 {version} 的选项里", None, None
    picked = [option for option in choice["options"] if option in picked]
    if len(picked) > 1 and not choice["multiple"]:
        return f"{name} 只能选一个选项", None, None
    return None, picked, where


def check(pages, response, dictionary=None) -> Checked:
    """按字典核对：选项字段走选项规则，其余字段原样交给 backend.buyback.check_extraction。"""
    choices = dictionary.choices() if dictionary else {}
    if not choices or not isinstance(response, dict):
        return check_extraction(pages, response)
    checked = check_extraction(pages, {
        name: (None if name in choices else item) for name, item in response.items()})
    for name, choice in choices.items():
        item = response.get(name)
        if item is None:
            continue
        problem, picked, where = _choice_problem(pages, name, item, choice, dictionary.version)
        if problem:
            checked.evidence[name] = _shown(item)
            checked.fail(problem, name)
            continue
        checked.values[name] = SEPARATOR.join(picked)
        checked.evidence[name] = {"value": picked if choice["multiple"] else picked[0], **where,
                                  "verified": True}
    return checked


def align(pages, response, dictionary=None):
    """按字典对齐，返回（对齐后的回答，被对齐过的字段名集合）。"""
    choices = dictionary.choices() if dictionary else {}
    if not choices or not isinstance(response, dict):
        return align_response(pages, response)
    aligned, changed = align_response(pages, {
        name: (None if name in choices else item) for name, item in response.items()})
    aligned = copy.copy(aligned)
    for name in choices:
        if name not in response:
            continue
        item = aligned[name] = response[name]
        if _locate_quote(pages, name, item) is None:
            # 选项字段只对齐原句：容忍版面空白上的差异，换成页文字里的原样写法。
            fixed = _locate_quote(pages, name, item, layout=True)
            if fixed is not None:
                aligned[name] = {"value": item["value"], "page": fixed["page"], "quote": fixed["quote"]}
                changed.add(name)
    return aligned, changed
