"""回购抽取 v1 的字段字典、原句核对和金额换算。"""

import json
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from backend.common.text import clean_text
from backend.evidence import AMOUNT, CN_DATE, ISO_DATE, locate, normalized

TEXT_FIELDS = ("stage", "purpose", "funding_source")
MONEY_FIELDS = ("amount_lower", "amount_upper", "price_cap", "repurchased_amount")
FIELDS = ("first_plan_date", *TEXT_FIELDS, *MONEY_FIELDS)
UNITS = {"元": 0, "万元": 4, "亿元": 8}


def amount_in_yuan(raw):
    """仅换算已注明单位的字符串；模型须以 null 表示缺失。"""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise TypeError("金额必须是带单位的原文字符串")
    match = AMOUNT.fullmatch(normalized(raw.strip()))
    if match is None:
        raise ValueError("金额格式无效，需使用元、万元或亿元")
    number, fraction, unit = match.groups()
    value = Decimal(number.replace(",", "") + (fraction or ""))
    # 通过移动小数点实现精确换算，避免 Decimal 默认有效位数导致静默舍入。
    sign, digits, exponent = value.as_tuple()
    return Decimal((sign, digits, exponent + UNITS[unit]))


def amount_bounds(lower, upper):
    minimum, maximum = amount_in_yuan(lower), amount_in_yuan(upper)
    if minimum is not None and maximum is not None and maximum < minimum:
        raise ValueError("金额上限小于下限")
    return minimum, maximum


def quote_matches(pages, page, quote):
    """页码从 1 起算，不折叠空白，不跨页拼接或进行模糊匹配。"""
    return (
        type(page) is int
        and 1 <= page <= len(pages)
        and isinstance(quote, str)
        and bool(quote.strip())
        and quote in pages[page - 1]
    )


def plan_date(raw):
    raw = normalized(raw)
    match = CN_DATE.fullmatch(raw) or ISO_DATE.fullmatch(raw)
    if not match:
        raise ValueError("首次预案日需为明确的年月日")
    try:
        return date(*(int(part) for part in match.groups()))
    except ValueError as exc:
        raise ValueError("首次预案日不是有效日期") from exc


@dataclass
class Checked:
    """逐字段的核对结果。passed 为真才允许入库。"""

    values: dict  # 换算后的值；没通过或未披露的字段为 None
    evidence: dict  # 每个字段的原文值、页码、原句、verified，没通过时带 reason
    problems: dict = field(default_factory=dict)  # 字段名 -> 不通过的原因
    errors: list = field(default_factory=list)  # 不属于单个字段的问题，如字段集合不符
    reasons: list = field(default_factory=list)  # 全部原因，按发现的先后

    @property
    def passed(self):
        return not self.reasons

    def fail(self, reason, name=None):
        self.reasons.append(reason)
        if name is None:
            self.errors.append(reason)
        else:
            self.problems[name] = reason
            shown = self.evidence[name] if isinstance(self.evidence[name], dict) else {}
            self.evidence[name] = {**shown, "verified": False, "reason": reason}


def _match_evidence(pages, name, item, layout=False):
    kind = "金额" if name in MONEY_FIELDS else "日期" if name == "first_plan_date" else None
    return locate(pages, name, item, kind, layout)


def _evidence_problem(pages, name, item):
    return _match_evidence(pages, name, item)[1]


def _text(value):
    """模型把值写成对象、数组、数字时，转成能直接展示的文字。"""
    if value is None:
        return None
    if isinstance(value, str):
        return clean_text(value)
    try:
        return clean_text(json.dumps(value, ensure_ascii=False, default=str)[:300])
    except (RecursionError, ValueError):
        return "模型返回的值过大或嵌套过深"


def _shown(item):
    """没通过核对的证据也要能原样展示：只留值、页码、原句三样，形状不对的转成文字。"""
    if not isinstance(item, dict):
        return {"value": _text(item), "page": None, "quote": None}
    page = item.get("page")
    return {"value": _text(item.get("value")), "page": page if type(page) is int else None,
            "quote": _text(item.get("quote"))}


def check_extraction(pages, response) -> Checked:
    """逐字段核对并换算，不通过的也照样返回，供评测统计；规则与入库把关完全一致。"""
    checked = Checked(values=dict.fromkeys(FIELDS), evidence=dict.fromkeys(FIELDS))
    if not isinstance(response, dict):
        checked.fail("返回的字段与回购 v1 字段字典不符")
        return checked
    if set(response) != set(FIELDS):
        checked.fail("返回的字段与回购 v1 字段字典不符")
    raw = dict.fromkeys(FIELDS)
    for name in FIELDS:
        item = response.get(name)
        if item is None:
            continue
        checked.evidence[name] = _shown(item)
        matched, problem = _match_evidence(pages, name, item)
        if problem:
            checked.fail(problem, name)
            continue
        raw[name] = matched["value"]
        checked.evidence[name] = {**matched, "verified": True}

    def convert(name, function, value):
        try:
            checked.values[name] = function(value)
        except (TypeError, ValueError) as exc:
            checked.fail(str(exc), name)

    for name in TEXT_FIELDS:
        # 原句跨行时字段值里带着版面换行，证据里原样保留，入库的值去掉换行。
        checked.values[name] = raw[name] and raw[name].replace("\n", "")
    convert("amount_lower", amount_in_yuan, raw["amount_lower"])
    convert("amount_upper", amount_in_yuan, raw["amount_upper"])
    lower, upper = checked.values["amount_lower"], checked.values["amount_upper"]
    if lower is not None and upper is not None and upper < lower:
        checked.fail("金额上限小于下限")
    price = raw["price_cap"]
    if price is not None:
        price = price.removesuffix("/股").removesuffix("／股")
    convert("price_cap", amount_in_yuan, price)
    convert("repurchased_amount", amount_in_yuan, raw["repurchased_amount"])
    if raw["first_plan_date"] is not None:
        convert("first_plan_date", plan_date, raw["first_plan_date"])
    return checked


def verify_extraction(pages, response):
    """每个已填写字段必须带所在页的逐字证据；同时保留原文和核对结果。任何一处不过就报错。"""
    checked = check_extraction(pages, response)
    if not checked.passed:
        raise ValueError(checked.reasons[0])
    return checked.values, checked.evidence
