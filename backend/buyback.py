"""回购抽取 v1 的字段字典、原句核对和金额换算。"""

import json
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

TEXT_FIELDS = ("stage", "purpose", "funding_source")
MONEY_FIELDS = ("amount_lower", "amount_upper", "price_cap", "repurchased_amount")
FIELDS = ("first_plan_date", *TEXT_FIELDS, *MONEY_FIELDS)
UNITS = {"元": 0, "万元": 4, "亿元": 8}
# 拒绝无单位、科学计数和不完整的千分位分组。原始引文照原样核对。
AMOUNT = re.compile(r"([0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(\.[0-9]+)?\s*(亿元|万元|元)")


def amount_in_yuan(raw):
    """仅换算已注明单位的字符串；模型须以 null 表示缺失。"""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise TypeError("金额必须是带单位的原文字符串")
    match = AMOUNT.fullmatch(raw.strip().replace("，", ","))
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
    # 版面抽出的日期常带空格（如“2024 年 4 月 26 日”），和金额一样容忍数字两侧的空白。
    match = re.fullmatch(r"([0-9]{4})\s*年\s*([0-9]{1,2})\s*月\s*([0-9]{1,2})\s*日", raw)
    if not match and not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", raw):
        raise ValueError("首次预案日需为明确的年月日")
    try:
        if match:
            return date(*(int(part) for part in match.groups()))
        return date.fromisoformat(raw)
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


NUMERIC_FIELDS = ("first_plan_date", *MONEY_FIELDS)
# 数字内部（数字、小数点、千分位逗号之间）夹着空白：分不清是一个数还是两个。
SPLIT_NUMBER = re.compile(r"[0-9.,，]\s+[0-9.,，]")


def _previous(text, index):
    """index 左边第一个非空白字符的位置；没有返回 -1。"""
    index -= 1
    while index >= 0 and text[index].isspace():
        index -= 1
    return index


def _stands_alone(text, start, end):
    """text[start:end] 是不是一个完整的数：忽略空白后，左边不能紧挨着数字、小数点、正负号，
    也不能是“数字加千分位逗号”；右边不能紧挨着数字。

    版面抽出的文字里，“1. 25亿元”可能就是 1.25 亿元，只看字面会把“25亿元”当成完整金额。
    """
    left = _previous(text, start)
    if left >= 0:
        if text[left] in "0123456789.+负－-":
            return False
        if text[left] in ",，":
            before = _previous(text, left)
            if before >= 0 and text[before].isdigit():
                return False
    right = end
    while right < len(text) and text[right].isspace():
        right += 1
    return not (text[end - 1].isdigit() and right < len(text) and text[right].isdigit())


def _evidence_problem(pages, name, item):
    """核对一个已填写字段的证据，返回不通过的原因；通过返回 None。"""
    if not isinstance(item, dict) or set(item) != {"value", "page", "quote"}:
        return f"{name} 缺少字段值、页码或原句"
    raw, page, quote = item["value"], item["page"], item["quote"]
    if not quote_matches(pages, page, quote):
        return f"{name} 的原句未在指定页找到"
    if not isinstance(raw, str) or not raw.strip() or raw not in quote:
        return f"{name} 的字段值未逐字出现在原句中"
    if name in NUMERIC_FIELDS:
        kind = "金额" if name in MONEY_FIELDS else "日期"
        if SPLIT_NUMBER.search(raw):
            return f"{name} 的数字被空白隔开，无法确认是不是同一个数"
        # 引文开头也有可能截掉数字，例如把“11万元”的后缀抄成“1万元”。
        text = pages[page - 1]
        alone = any(
            _stands_alone(text, q.start() + v.start(), q.start() + v.end())
            for q in re.finditer(re.escape(quote), text)
            for v in re.finditer(re.escape(raw), quote)
        )
        if not alone:
            return f"{name} 不是原文中的完整{kind}"
    return None


def _text(value):
    """模型把值写成对象、数组、数字时，转成能直接展示的文字。"""
    if value is None or isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, default=str)[:300]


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
        problem = _evidence_problem(pages, name, item)
        if problem:
            checked.fail(problem, name)
            continue
        raw[name] = item["value"]
        checked.evidence[name] = {**item, "verified": True}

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
