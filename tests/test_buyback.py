"""用虚构公告逐字核对证据和金额，测试无需数据库、模型或 PDF。"""

import unittest
from datetime import date
from decimal import Decimal

from backend.buyback import (
    FIELDS,
    amount_bounds,
    amount_in_yuan,
    check_extraction,
    plan_date,
    quote_matches,
    verify_extraction,
)


class AmountTests(unittest.TestCase):
    def test_units_and_grouping(self):
        for raw, expected in (
            ("5,000万元", "50000000"), ("1.25亿元", "125000000"),
            ("1，234.56元", "1234.56"), ("0元", "0"),
            ("123456789012345678901234567890.01元", "123456789012345678901234567890.01"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(amount_in_yuan(raw), Decimal(expected))

    def test_missing_lower_limit_stays_null(self):
        self.assertEqual(amount_bounds(None, "5,000万元"), (None, Decimal(50000000)))

    def test_reversed_limits(self):
        with self.assertRaisesRegex(ValueError, "上限小于下限"):
            amount_bounds("1亿元", "9,999万元")

    def test_invalid_amounts(self):
        with self.assertRaises(TypeError):
            amount_in_yuan(0)
        for raw in ("", "12,34元", "100", "约1千万元", "-5万元"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                amount_in_yuan(raw)


class EvidenceTests(unittest.TestCase):
    def test_exact_page_and_substring(self):
        pages = ["示例科技回购公告", "拟以自有资金回购。"]
        self.assertTrue(quote_matches(pages, 2, "以自有资金回购"))
        for page, text in (
            (1, "自有资金"), (2, "自有 资金"), (2, ""), (3, "回购"), (True, "示例"),
            (1, "公告拟以"),
        ):
            with self.subTest(page=page, text=text):
                self.assertFalse(quote_matches(pages, page, text))

    def test_verified_fields_preserve_original_text(self):
        pages = ["示例科技首次预案日为2025年3月4日。", "回购不超过1亿元，最高价12.80元/股。"]
        fields = dict.fromkeys(FIELDS)
        fields.update(
            first_plan_date={"page": 1, "value": "2025年3月4日", "quote": pages[0]},
            amount_upper={"page": 2, "value": "1亿元", "quote": pages[1]},
            price_cap={"page": 2, "value": "12.80元/股", "quote": pages[1]},
        )
        values, evidence = verify_extraction(pages, fields)
        self.assertEqual(values["first_plan_date"], date(2025, 3, 4))
        self.assertIsNone(values["amount_lower"])
        self.assertEqual(values["amount_upper"], Decimal(100000000))
        self.assertEqual(values["price_cap"], Decimal("12.80"))
        self.assertEqual(evidence["amount_upper"], {
            **fields["amount_upper"], "verified": True, "quote_start": 0, "quote_end": len(pages[1]),
            "value_start": 5, "value_end": 8,
        })

    def test_fabricated_value_or_evidence_fails(self):
        pages = ["回购上限为2万元。"]
        for value, quote in (("1万元", pages[0]), ("2万元", "回购下限为2万元。")):
            fields = dict.fromkeys(FIELDS)
            fields["amount_upper"] = {"value": value, "quote": quote, "page": 1}
            with self.subTest(value=value), self.assertRaises(ValueError):
                verify_extraction(pages, fields)

    def test_missing_fields_fail(self):
        with self.assertRaises(ValueError):
            verify_extraction(["示例科技"], {})

    def test_amount_must_be_a_complete_number_on_the_source_page(self):
        pages = ["前次以11万元回购，本次上限为1万元。"]
        fields = dict.fromkeys(FIELDS)
        fields["amount_upper"] = {"value": "1万元", "quote": "1万元回购", "page": 1}
        with self.assertRaisesRegex(ValueError, "完整金额"):
            verify_extraction(pages, fields)
        fields["amount_upper"]["quote"] = pages[0]
        self.assertEqual(verify_extraction(pages, fields)[0]["amount_upper"], Decimal(10000))

        fields["amount_upper"] = {"value": "000万元", "quote": ",000万元", "page": 1}
        with self.assertRaisesRegex(ValueError, "完整金额"):
            verify_extraction(["回购上限为10,000万元。"], fields)


class CheckTests(unittest.TestCase):
    def test_every_field_gets_its_own_verdict_and_reason(self):
        pages = ["示例科技于 2025 年 3 月 4 日通过方案。回购不低于2亿元，不超过1亿元，价格上限12元/股。"]
        fields = dict.fromkeys(FIELDS)
        fields.update(
            first_plan_date={"page": 1, "value": "2025 年 3 月 4 日", "quote": "于 2025 年 3 月 4 日通过"},
            stage={"page": 1, "value": "预案", "quote": "通过方案"},
            amount_lower={"page": 1, "value": "2亿元", "quote": "不低于2亿元"},
            amount_upper={"page": 1, "value": "1亿元", "quote": "不超过1亿元"},
            price_cap={"page": 1, "value": "12元/股", "quote": "价格上限12元/股"},
            purpose="员工持股",
        )
        checked = check_extraction(pages, fields)
        self.assertFalse(checked.passed)
        self.assertEqual(checked.values["first_plan_date"], date(2025, 3, 4))
        self.assertEqual(checked.values["price_cap"], Decimal(12))
        self.assertEqual(checked.problems, {
            "stage": "stage 的字段值未逐字出现在原句中", "purpose": "purpose 缺少字段值、页码或原句"})
        self.assertEqual(checked.errors, ["金额上限小于下限"])
        self.assertEqual(checked.reasons, [*checked.problems.values(), "金额上限小于下限"])
        self.assertEqual(checked.evidence["stage"], {**fields["stage"], "verified": False,
                                                     "reason": "stage 的字段值未逐字出现在原句中"})
        self.assertEqual(checked.evidence["purpose"]["value"], "员工持股")
        self.assertTrue(checked.evidence["price_cap"]["verified"])
        self.assertIsNone(checked.evidence["funding_source"])
        with self.assertRaisesRegex(ValueError, "stage 的字段值"):
            verify_extraction(pages, fields)

    def test_wrong_field_set_is_reported_but_known_fields_are_still_checked(self):
        checked = check_extraction(["回购上限为2万元。"], {
            "amount_upper": {"page": 1, "value": "2万元", "quote": "上限为2万元"}, "多余": None})
        self.assertEqual(checked.errors, ["返回的字段与回购 v1 字段字典不符"])
        self.assertEqual(checked.values["amount_upper"], Decimal(20000))
        self.assertFalse(check_extraction(["示例"], None).passed)

    def test_layout_whitespace_in_dates_and_line_breaks_in_text(self):
        self.assertEqual(plan_date("2025 年 3 月 4\n日"), date(2025, 3, 4))
        self.assertEqual(plan_date("2025 -03-04"), date(2025, 3, 4))
        for raw in ("2025/3/4", "2025年3月", "2025 -0 3-04", "2025年13月4日"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                plan_date(raw)
        fields = dict.fromkeys(FIELDS)
        fields["purpose"] = {"page": 1, "value": "员工\n持股计划", "quote": "用于员工\n持股计划"}
        values, evidence = verify_extraction(["回购用于员工\n持股计划。"], fields)
        self.assertEqual(values["purpose"], "员工持股计划")
        self.assertEqual(evidence["purpose"]["value"], "员工\n持股计划")
