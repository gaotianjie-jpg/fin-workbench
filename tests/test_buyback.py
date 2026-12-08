"""用虚构公告逐字核对证据和金额，测试无需数据库、模型或 PDF。"""

import unittest
from datetime import date
from decimal import Decimal

from backend.buyback import FIELDS, amount_bounds, amount_in_yuan, quote_matches, verify_extraction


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
        self.assertEqual(evidence["amount_upper"], {**fields["amount_upper"], "verified": True})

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
