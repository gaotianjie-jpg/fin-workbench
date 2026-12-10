"""原句对齐：只容忍空白和版面符号上的走样，内容不同照样对不上。样例均为虚构。"""

import unittest
from decimal import Decimal

from backend.buyback import FIELDS, check_extraction
from backend.extraction.align import align_field, align_response

PAGE = ("示例科技于 2025 年 3 月 4\n日召开董事会，同意使用自有资金或自\n筹资金回购，资金总额不低于人民币 3,000 万元，"
        "用于员工\n持股计划。\n前次以11万元回购，本次上限为1万元。")


class AlignTests(unittest.TestCase):
    def run_check(self, page, name, value, quote):
        fields = dict.fromkeys(FIELDS)
        fields[name] = {"value": value, "page": 1, "quote": quote}
        aligned, _ = align_response([page], fields)
        return check_extraction([page], aligned)

    def test_joined_lines_and_dropped_spaces_are_restored_to_source_text(self):
        fixed = align_field([PAGE], "purpose", {"value": "员工持股计划", "page": 1, "quote": "用于员工持股计划。"})
        self.assertEqual(fixed, {"value": "员工\n持股计划", "page": 1, "quote": "用于员工\n持股计划。"})
        fixed = align_field([PAGE], "amount_lower", {"value": "3,000万元", "page": 1,
                                                     "quote": "资金总额不低于人民币3,000万元"})
        self.assertEqual(fixed["value"], "3,000 万元")
        self.assertIn(fixed["quote"], PAGE)

    def test_quote_is_never_extended_to_reach_the_value(self):
        # 模型把原句截在行尾、字段值却写到了下一行：不替它把原句接长，照样判不过。
        for name, value, quote in (
            ("first_plan_date", "2025 年 3 月 4 日", "示例科技于 2025 年 3 月 4"),
            ("funding_source", "自有资金或自筹资金", "筹资金回购"),
        ):
            with self.subTest(name=name):
                self.assertIsNone(align_field([PAGE], name, {"value": value, "page": 1, "quote": quote}))
        # 审查复现：把下限报成上限的数，原句只抄到“上限”。
        page = "下限12元，上限18元"
        self.assertIsNone(align_field([page], "amount_lower", {"value": "18元", "page": 1, "quote": "上限"}))
        checked = self.run_check(page, "amount_lower", "18元", "上限")
        self.assertFalse(checked.passed)
        self.assertIsNone(checked.values["amount_lower"])

    def test_different_content_stays_unmatched(self):
        for name, value, quote in (
            ("purpose", "股权激励", "用于股权激励。"),  # 原文没有这句话
            ("amount_upper", "2万元", "本次上限为2万元"),  # 数字不同
            ("amount_upper", "1万元", "前次以11万元回购"),  # 只抄了金额的后半截
            ("purpose", "员工持股计划", "同意使用自有资金"),  # 字段值离原句很远
        ):
            with self.subTest(value=value, quote=quote):
                self.assertIsNone(align_field([PAGE], name, {"value": value, "page": 1, "quote": quote}))
        self.assertIsNone(align_field([PAGE], "purpose", {"value": "员工", "page": 2, "quote": "用于员工"}))
        self.assertIsNone(align_field([PAGE], "purpose", {"value": "员工", "quote": "用于员工"}))

    def test_response_keeps_exact_fields_untouched_and_reports_changes(self):
        response = dict.fromkeys(FIELDS)
        response["amount_upper"] = {"value": "1万元", "page": 1, "quote": "本次上限为1万元"}
        response["funding_source"] = {"value": "自有资金或自筹资金", "page": 1, "quote": "同意使用自有资金或自筹资金回购"}
        response["stage"] = {"value": "终止", "page": 1, "quote": "终止回购"}
        aligned, changed = align_response([PAGE], response)
        self.assertEqual(changed, {"funding_source"})
        self.assertIs(aligned["amount_upper"], response["amount_upper"])
        self.assertIs(aligned["stage"], response["stage"])
        checked = check_extraction([PAGE], aligned)
        self.assertEqual(list(checked.problems), ["stage"])
        self.assertEqual(checked.values["funding_source"], "自有资金或自筹资金")
        self.assertEqual(checked.values["amount_upper"], Decimal(10000))
        self.assertEqual(align_response([PAGE], "不是对象"), ("不是对象", set()))


class ReviewRegressionTests(unittest.TestCase):
    """审查第 1 条：对齐只许抹平空白，不许改变数字，也不许吞掉版面符号。"""

    def run_check(self, page, name, value, quote):
        fields = dict.fromkeys(FIELDS)
        fields[name] = {"value": value, "page": 1, "quote": quote}
        aligned, _ = align_response([page], fields)
        return check_extraction([page], aligned)

    def test_number_split_by_whitespace_is_ambiguous_and_rejected(self):
        cases = (
            # 页文，字段，模型给的值，模型给的原句
            ("上限1. 25亿元。", "amount_upper", "25亿元", "上限1.25亿元。"),  # 1.25 亿被核成 25 亿
            ("上限1. 25亿元。", "amount_upper", "25亿元", "上限1. 25亿元。"),  # 逐字照抄也一样
            ("上限1. 25亿元。", "amount_upper", "1.25亿元", "上限1.25亿元。"),  # 分不清是 1.25 还是序号加 25
            ("合计 3 5,000万元", "amount_upper", "5,000万元", "合计 3 5,000万元"),  # 可能是 35,000
            ("合计 3 5,000万元", "amount_upper", "35,000万元", "合计35,000万元"),
            ("上限1, 000万元", "amount_upper", "000万元", "上限1, 000万元"),
            ("上限1, 000万元", "amount_upper", "1,000万元", "上限1,000万元"),
            ("价格不超过1 2.50元/股", "price_cap", "2.50元/股", "不超过1 2.50元/股"),
            ("亏损- 500万元", "repurchased_amount", "500万元", "亏损- 500万元"),
            ("示例科技于 20 25年3月4日召开", "first_plan_date", "2025年3月4日", "于2025年3月4日召开"),
            ("示例科技于 12025年3月4日召开", "first_plan_date", "2025年3月4日", "2025年3月4日召开"),
            ("截至2025-03-041日", "first_plan_date", "2025-03-04", "截至2025-03-04"),
        )
        for page, name, value, quote in cases:
            with self.subTest(page=page, value=value):
                checked = self.run_check(page, name, value, quote)
                self.assertFalse(checked.passed)
                self.assertIsNone(checked.values[name])
                self.assertIn(name, checked.problems)

    def test_whitespace_between_number_and_unit_or_around_date_parts_is_tolerated(self):
        cases = (
            ("不超过人民币 5,000 万元（含）", "amount_upper", "5,000万元", "不超过人民币5,000万元", Decimal(50000000)),
            ("不超过人民币\u30005,000\t万元", "amount_upper", "5,000万元", "不超过人民币5,000万元", Decimal(50000000)),
            ("价格上限 26.35 元/股（含）", "price_cap", "26.35元/股", "价格上限26.35元/股", Decimal("26.35")),
            ("金额，5000万元起", "amount_lower", "5000万元", "金额，5000万元", Decimal(50000000)),
        )
        for page, name, value, quote, expected in cases:
            with self.subTest(page=page):
                checked = self.run_check(page, name, value, quote)
                self.assertTrue(checked.passed, checked.reasons)
                self.assertEqual(checked.values[name], expected)
        checked = self.run_check("示例科技于 2025 年 3 月 4\n日召开董事会", "first_plan_date", "2025年3月4日",
                                 "于2025年3月4日召开")
        self.assertTrue(checked.passed, checked.reasons)
        self.assertEqual(checked.evidence["first_plan_date"]["value"], "2025 年 3 月 4\n日")

    def test_private_use_characters_are_never_dropped_from_the_value(self):
        page = "甲\ue000乙丙用于注销"
        # 值里夹着版面符号：不能当它不存在。
        self.assertIsNone(align_field([page], "purpose", {"value": "甲乙", "page": 1, "quote": "甲乙丙"}))
        self.assertFalse(self.run_check(page, "purpose", "甲乙", "甲乙丙").passed)
        # 符号落在原句里、值以外的地方：可以忽略。
        fixed = align_field([page], "purpose", {"value": "注销", "page": 1, "quote": "甲乙丙用于注销"})
        self.assertEqual(fixed, {"value": "注销", "page": 1, "quote": "甲\ue000乙丙用于注销"})

    def test_aligned_value_always_lies_inside_the_models_own_quote(self):
        page = "回购用于员工\n持股计划。资金来源为自有资金。"
        fixed = align_field([page], "purpose", {"value": "员工持股计划", "page": 1, "quote": "用于员工持股计划"})
        self.assertEqual(fixed["quote"], "用于员工\n持股计划")
        self.assertIn(fixed["value"], fixed["quote"])
        self.assertIsNone(align_field([page], "funding_source",
                                      {"value": "自有资金", "page": 1, "quote": "用于员工持股计划。资金来源为"}))
