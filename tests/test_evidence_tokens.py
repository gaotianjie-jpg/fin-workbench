"""回购证据在页内的完整记号、原文坐标。"""
import pytest

from backend.buyback import FIELDS, check_extraction
from backend.extraction.align import align_response


def check(page, value, quote=None, name="amount_upper"):
    fields = dict.fromkeys(FIELDS)
    fields[name] = {"value": value, "page": 1, "quote": page if quote is None else quote}
    aligned, _ = align_response([page], fields)
    return check_extraction([page], aligned)


@pytest.mark.parametrize(("page", "value", "passed"), [
    ("上限1．25亿元", "25亿元", False),
    ("上限２5亿元", "5亿元", False),
    ("不超过人民币 ５，０００ 万元（含）", "5,000万元", True),
    ("拟回购金额区间为10 - 25万元", "25万元", True),
    ("区间10万元—25万元", "25万元", True),
    ("区间10 - 125万元", "25万元", False),
    ("金额（500万元）", "500万元", False),
    ("金额（人民币 500 万元）", "500万元", False),
    ("金额1,20万元", "20万元", False),
    ("金额1.25亿元", "1 .25亿元", False),
    ("不超过500万元（含）", "500万元", True),
    *[(f"原文{sign}{space}500万元", value, False)
      for sign in "−－﹣–—-负" for space in ("", " ")
      for value in ("500万元", f"{sign}{space}500万元")],
    *[(f"区间１０{sep}{sign}{sep}２５万元", "25万元", True)
      for sign in "−－﹣–—-" for sep in ("", " ", "\t")],
    *[("金额" + "12,345.67"[:i] + space + "12,345.67"[i:] + "元", value, False)
      for i in range(1, len("12,345.67")) for space in (" ", "\n", "\u3000")
      for value in ("12,345.67元", "67元")],
])
def test_amount_tokens(page, value, passed):
    assert check(page, value).passed is passed


@pytest.mark.parametrize("space", ["", " ", "\n"])
def test_shared_unit_has_specific_reason(space):
    result = check(f"拟回购区间为１０{space}－{space}２５万元", "10万元", name="amount_lower")
    assert "区间左端与右端共用单位，原文没有逐字出现" in result.problems["amount_lower"]


@pytest.mark.parametrize(("page", "value", "passed"), [
    ("董事会于2025-03-04 15:00:00通过首次预案", "2025-03-04", True),
    ("截止２０２５－０３－０４\t１５：００", "2025-03-04", True),
    ("２０２５ 年 ３ 月 ４ 日", "2025年3月4日", True),
    *[(side + "2025-03-04", "2025-03-04", False) for side in ("1", "１")],
    *[("2025-03-04" + side, "2025-03-04", False) for side in ("1", "１")],
    ("2025年3月4日１", "2025年3月4日", False),
    ("20 25年3月4日", "2025年3月4日", False),
])
def test_date_tokens(page, value, passed):
    assert check(page, value, name="first_plan_date").passed is passed


@pytest.mark.parametrize("prefix", ["", "𠮷"])
def test_positions_select_legal_occurrence_and_preserve_original(prefix):
    page = prefix + "预算125万元，实际回购２５ 万元。"
    result = check(page, "25万元", "25万元")
    assert result.passed, result.reasons
    item = result.evidence["amount_upper"]
    assert item["quote"] == item["value"] == "２５ 万元"
    start = 12 + (2 if prefix else 0)
    for field in ("quote", "value"):
        assert (item[field + "_start"], item[field + "_end"]) == (start, start + 5)


def test_positions_for_literal_repeated_quote_and_text():
    page = "预算125万元，实际回购25万元。"
    item = check(page, "25万元", "25万元").evidence["amount_upper"]
    assert (item["quote_start"], item["value_start"]) == (12, 12)
    page = "𠮷董事会同意用于员工\n持股计划。"
    item = check(page, "员工持股", "用于员工持股计划", "purpose").evidence["purpose"]
    raw = page.encode("utf-16-le")
    for field in ("quote", "value"):
        start, end = item[field + "_start"], item[field + "_end"]
        assert raw[start * 2:end * 2].decode("utf-16-le") == item[field]


@pytest.mark.parametrize(("source", "value"), [
    ("金额١25万元", "25万元"),  # 超出语法的十进制数字不能成为合法尾数的左边界
    ("金额1e25万元", "25万元"),
    ("金额负人民币 500万元", "500万元"),
])
def test_invalid_numeric_context_cannot_supply_a_positive_suffix(source, value):
    assert not check(source, value, value).passed


def test_unwritten_left_endpoint_reason_survives_layout_differences():
    result = check("原文区间：10 - 25万元", "10万元", "区间:10-25万元", "amount_lower")
    assert "区间左端与右端共用单位，原文没有逐字出现" in result.problems["amount_lower"]


def test_nfkc_expansion_and_composition_map_back_to_original_text():
    page = "𠮷㍿企业第㉕号公告，cafe\u0301。"
    for value, original in (("株式会社", "㍿"), ("25", "㉕"), ("café", "cafe\u0301")):
        result = check(page, value, value, "purpose")
        assert result.passed, result.reasons
        item = result.evidence["purpose"]
        assert item["value"] == original
        raw = page.encode("utf-16-le")
        assert raw[2 * item["value_start"]:2 * item["value_end"]].decode("utf-16-le") == original
    assert not check(page, "株", "株", "purpose").passed


@pytest.mark.parametrize(("page", "value", "passed"), [
    ("1 2025-03-04", "2025-03-04", False),
    ("１\t2025 年 3 月 4 日", "2025年3月4日", False),
    ("董事会于2025 - 03 - 04召开", "2025-03-04", True),
    ("首次预案２０２５ － ０３ － ０４ ０９：００", "2025-03-04", True),
    ("日期2025 - 0 3 - 04", "2025-03-04", False),
])
def test_spacing_around_date_parts(page, value, passed):
    assert check(page, value, name="first_plan_date").passed is passed


@pytest.mark.parametrize("page", [
    "区间10 - （25万元）", "区间10 - （人民币25万元）",
    "区间10 - （-25万元）", "区间10 - -25万元",
])
def test_negative_right_endpoint_is_rejected(page):
    assert not check(page, "25万元", "25万元").passed


def test_shared_unit_reason_applies_to_short_quote_of_left_endpoint_only():
    page = "区间10 - 210万元，其他安排另行公布"
    result = check(page, "10万元", "10", "amount_lower")
    assert "区间左端与右端共用单位，原文没有逐字出现" in result.problems["amount_lower"]
    result = check(page, "10万元", "其他安排", "amount_lower")
    assert "共用单位" not in result.problems["amount_lower"]
