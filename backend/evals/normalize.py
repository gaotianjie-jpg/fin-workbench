"""把一格的值变成可以比较的样子。打分只比值：金额换算成元、日期按年月日、文本去掉空白后完全相同。

打分不看原句核对过没过（那是程序核对单独报的通过率），所以这里直接从模型给的原文值换算，
换算不了的（单位不合规、日期不成日期）记成 Invalid：算"填了但不对"。
"""

from dataclasses import dataclass
from decimal import Decimal

from backend.buyback import FIELDS, MONEY_FIELDS, amount_in_yuan, plan_date

SEPARATOR = "；"  # 多选的选项字段，几个选项之间用它隔开（和字段字典里的一致）

FIELD_LABELS = {
    "first_plan_date": "首次预案日", "stage": "阶段", "purpose": "用途", "funding_source": "资金来源",
    "amount_lower": "金额下限", "amount_upper": "金额上限", "price_cap": "价格上限",
    "repurchased_amount": "已回购金额",
}
NUMBER_FIELDS = (*MONEY_FIELDS, "first_plan_date")


@dataclass(frozen=True)
class Invalid:
    """填了值但换算不了。两个 Invalid 永不相等，所以写法不合规的格不会被当成一致。"""

    raw: str

    def __eq__(self, other):
        return False

    def __hash__(self):
        return hash(("invalid", self.raw))


def raw_value(cell):
    """一格的原文值；空格子返回 None。cell 是 {value, page, quote} 或 None。"""
    if not isinstance(cell, dict):
        return None
    value = cell.get("value")
    if isinstance(value, list):  # 多选的选项字段，模型给的是选项的数组
        value = SEPARATOR.join(str(item) for item in value) or None
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    return value


def normalize(field, cell):
    """返回可比较的值：金额是 Decimal（元），日期是 ISO 字符串，文本是去空白的字符串，空是 None。"""
    raw = raw_value(cell)
    if raw is None:
        return None
    if not isinstance(raw, str):
        return Invalid(str(raw))
    text = "".join(raw.split())  # 版面带来的空格和换行不算数：“5,000万\n元”就是 5,000万元
    try:
        if field in MONEY_FIELDS:
            if field == "price_cap":
                text = text.removesuffix("/股").removesuffix("／股")
            return amount_in_yuan(text)
        if field == "first_plan_date":
            return plan_date(text).isoformat()
    except (TypeError, ValueError):
        return Invalid(raw)
    # 多选时选项的先后不算数：“甲；乙”和“乙；甲”是一样的答案。
    return SEPARATOR.join(sorted(part for part in text.split(SEPARATOR) if part))


def normalize_all(cells):
    cells = cells or {}
    return {name: normalize(name, cells.get(name)) for name in FIELDS}


def shown(value):
    """给页面和报告看的写法。"""
    if value is None:
        return None
    if isinstance(value, Invalid):
        return f"{value.raw}（写法不合规）"
    if isinstance(value, Decimal):
        return format(value, "f")
    return str(value)


def same(a, b):
    """两格算不算一样。都空算一样；Invalid 和谁都不一样。"""
    if a is None and b is None:
        return True
    if a is None or b is None or isinstance(a, Invalid) or isinstance(b, Invalid):
        return False
    return a == b
