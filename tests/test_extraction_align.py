"""原句对齐：只容忍空白和版面符号上的走样，内容不同照样对不上。样例均为虚构。"""

import unittest
from decimal import Decimal

from backend.buyback import FIELDS, check_extraction
from backend.extraction.align import align_field, align_response

PAGE = ("示例科技于 2025 年 3 月 4\n日召开董事会，同意使用自有资金或自\n筹资金回购，资金总额不低于人民币 3,000 万元，"
        "用于员工\n持股计划。\n前次以11万元回购，本次上限为1万元。")


class AlignTests(unittest.TestCase):
    def test_joined_lines_and_dropped_spaces_are_restored_to_source_text(self):
        fixed = align_field([PAGE], "purpose", {"value": "员工持股计划", "page": 1, "quote": "用于员工持股计划。"})
        self.assertEqual(fixed, {"value": "员工\n持股计划", "page": 1, "quote": "用于员工\n持股计划。"})
        fixed = align_field([PAGE], "amount_lower", {"value": "3,000万元", "page": 1,
                                                     "quote": "资金总额不低于人民币3,000万元"})
        self.assertEqual(fixed["value"], "3,000 万元")
        self.assertIn(fixed["quote"], PAGE)

    def test_quote_cut_at_line_end_is_extended_to_cover_the_value(self):
        fixed = align_field([PAGE], "first_plan_date", {
            "value": "2025 年 3 月 4 日", "page": 1, "quote": "示例科技于 2025 年 3 月 4"})
        self.assertEqual(fixed["value"], "2025 年 3 月 4\n日")
        self.assertEqual(fixed["quote"], "示例科技于 2025 年 3 月 4\n日")
        fixed = align_field([PAGE], "funding_source", {
            "value": "自有资金或自筹资金", "page": 1, "quote": "筹资金回购"})
        self.assertEqual(fixed["quote"], "自有资金或自\n筹资金回购")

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
