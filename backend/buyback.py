"""回购抽取 v1 的字段字典、原句核对和金额换算。"""

import re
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
    match = re.fullmatch(r"([0-9]{4})年([0-9]{1,2})月([0-9]{1,2})日", raw)
    if not match and not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", raw):
        raise ValueError("首次预案日需为明确的年月日")
    try:
        if match:
            return date(*(int(part) for part in match.groups()))
        return date.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError("首次预案日不是有效日期") from exc


def verify_extraction(pages, response):
    """每个已填写字段必须带所在页的逐字证据；同时保留原文和核对结果。"""
    if not isinstance(response, dict) or set(response) != set(FIELDS):
        raise ValueError("返回的字段与回购 v1 字段字典不符")
    values, evidence = {}, {}
    for name in FIELDS:
        item = response[name]
        if item is None:
            values[name] = evidence[name] = None
            continue
        if not isinstance(item, dict) or set(item) != {"value", "page", "quote"}:
            raise ValueError(f"{name} 缺少字段值、页码或原句")
        raw, page, quote = item["value"], item["page"], item["quote"]
        if not quote_matches(pages, page, quote):
            raise ValueError(f"{name} 的原句未在指定页找到")
        if not isinstance(raw, str) or not raw.strip() or raw not in quote:
            raise ValueError(f"{name} 的字段值未逐字出现在原句中")
        if name in MONEY_FIELDS:
            # 引文开头也有可能截掉数字，例如把“11万元”的后缀抄成“1万元”。
            boundary = r"(?<![0-9.+负－-])(?<![0-9][,，])"
            number = re.compile(boundary + re.escape(raw))
            text = pages[page - 1]
            occurrences = re.finditer(re.escape(quote), text)
            if not any(number.search(text, q.start(), q.end()) for q in occurrences):
                raise ValueError(f"{name} 不是原文中的完整金额")
        values[name] = raw
        evidence[name] = {**item, "verified": True}

    values["amount_lower"], values["amount_upper"] = amount_bounds(
        values["amount_lower"], values["amount_upper"]
    )
    price = values["price_cap"]
    if price is not None:
        price = price.removesuffix("/股").removesuffix("／股")
    values["price_cap"] = amount_in_yuan(price)
    values["repurchased_amount"] = amount_in_yuan(values["repurchased_amount"])
    if values["first_plan_date"] is not None:
        values["first_plan_date"] = plan_date(values["first_plan_date"])
    return values, evidence
