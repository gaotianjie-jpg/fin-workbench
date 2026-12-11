"""打分和归类的离线测试：分层规则、取值归一化、F1 的算法、每种错归到哪一类、埋错例。"""

from decimal import Decimal
from typing import ClassVar
from unittest import TestCase

from backend.buyback import FIELDS
from backend.evals import gold, scoring, silver, strata
from backend.evals.normalize import Invalid, normalize, same
from tests.evals_support import cell, cells


class StrataTests(TestCase):
    def test_titles_go_to_the_expected_layer(self):
        expected = {
            "关于以集中竞价交易方式回购股份方案的公告": "plan",
            "关于以集中竞价交易方式回购股份的预案": "plan",
            "回购股份报告书": "report",
            "以集中竞价交易方式回购股份的回购报告书暨行动进展公告": "report",
            "关于回购公司股份的进展公告": "progress",
            "关于首次回购公司股份的公告": "progress",
            "关于股份回购实施结果暨股份变动的公告": "completion",
            "关于提前终止回购公司股份暨回购实施结果的公告": "termination",
            "关于回购股份方案的更正公告": "correction",
            "关于回购注销部分限制性股票的公告": "restricted",
            "关于回购股份事项前十大股东持股情况的公告": "other",
            "关于控股股东进行质押式回购交易的公告": "other",
            "关于回购注销部分限制性股票通知债权人的公告": "other",
        }
        for title, layer in expected.items():
            self.assertEqual(strata.stratum(title), layer, title)

    def test_every_layer_has_a_label_and_gold_quota_is_twenty(self):
        self.assertEqual(sum(strata.GOLD_QUOTA.values()), 20)
        self.assertTrue(set(strata.GOLD_QUOTA) <= set(strata.LABELS))
        self.assertNotIn(strata.OTHER, strata.GOLD_QUOTA)


class NormalizeTests(TestCase):
    def test_money_compares_in_yuan_whatever_the_unit_or_layout(self):
        self.assertEqual(normalize("amount_upper", cell("6,000万元")), Decimal(60000000))
        self.assertEqual(normalize("amount_upper", cell("0.6 亿元")), normalize("amount_upper", cell("6,000万\n元")))
        self.assertEqual(normalize("price_cap", cell("26.35 元/股")), Decimal("26.35"))
        self.assertIsInstance(normalize("amount_upper", cell("1,870 万")), Invalid)

    def test_dates_and_text(self):
        self.assertEqual(normalize("first_plan_date", cell("2024 年 10 月 8 日")), "2024-10-08")
        self.assertEqual(normalize("purpose", cell("员工持股计划\n或股权激励")), "员工持股计划或股权激励")
        self.assertIsNone(normalize("stage", None))
        self.assertIsNone(normalize("stage", {"value": "  "}))

    def test_invalid_never_equals_anything(self):
        bad = normalize("amount_upper", cell("1,870 万"))
        self.assertFalse(same(bad, bad))
        self.assertTrue(same(None, None))
        self.assertFalse(same(None, Decimal(1)))


class ScoreTests(TestCase):
    def test_lecture_example(self):
        """讲义的算例：答案 100 个有值格，模型填了 95 格，其中 85 格对。"""
        answers, predictions = {}, {}
        for index in range(100):
            doc = f"d{index}"
            answers[doc] = cells(stage="进展")
            if index < 85:
                predictions[doc] = {"cells": cells(stage="进展"), "status": "ok"}
            elif index < 95:
                predictions[doc] = {"cells": cells(stage="完成"), "status": "ok"}
            else:
                predictions[doc] = {"cells": cells(), "status": "ok"}
        overall = scoring.score(predictions, answers)["overall"]
        self.assertAlmostEqual(overall["precision"], 85 / 95)
        self.assertAlmostEqual(overall["recall"], 0.85)
        self.assertAlmostEqual(overall["f1"], 0.872, places=3)

    def test_empty_cells_do_not_count_and_extra_counts_as_wrong(self):
        answers = {"a": cells(stage="进展")}
        predictions = {"a": {"cells": cells(stage="进展", amount_lower="0元"), "status": "ok"}}
        result = scoring.score(predictions, answers)
        self.assertEqual((result["overall"]["tp"], result["overall"]["fp"], result["overall"]["fn"]), (1, 1, 0))
        self.assertEqual(result["overall"]["tn"], 6)
        self.assertEqual([error["kind"] for error in result["errors"]], ["zero_for_missing"])

    def test_failed_document_counts_as_all_missed(self):
        answers = {"a": cells(stage="进展", amount_upper="1亿元")}
        result = scoring.score({"a": {"cells": None, "status": "failed"}}, answers)
        self.assertEqual((result["overall"]["fn"], result["overall"]["recall"], result["overall"]["f1"]), (2, 0, 0))

    def classify(self, field, gold_value, pred_value, *, golds=None, preds=None, info=None):
        golds = cells(**{field: gold_value, **(golds or {})})
        preds = cells(**{field: pred_value, **(preds or {})})
        result = scoring.score({"a": {"cells": preds, "detail": {field: info or {}}, "status": "ok"}}, {"a": golds})
        return [error["kind"] for error in result["errors"] if error["field"] == field]

    def test_each_kind_of_error(self):
        self.assertEqual(self.classify("amount_upper", "6,000万元", "6,000亿元"), ["magnitude"])
        self.assertEqual(self.classify("amount_upper", "6,000万元", "600万元"), ["magnitude"])
        self.assertEqual(self.classify("amount_upper", "6,000万元", "5,900万元"), ["value_wrong"])
        self.assertEqual(self.classify("amount_upper", "6,000万元", "5,900万元", info={"in_doc": False}), ["fabricated"])
        self.assertEqual(self.classify("amount_upper", None, "5,900万元", info={"in_doc": False}), ["fabricated"])
        self.assertEqual(self.classify("amount_upper", None, "5,900万元", info={"in_doc": True}), ["extra_number"])
        self.assertEqual(self.classify("amount_upper", "6,000万元", None), ["missed_number"])
        self.assertEqual(self.classify("repurchased_amount", "2,543万元", "6,000万元",
                                       golds={"amount_upper": "6,000万元"}, preds={"amount_upper": "6,000万元"}),
                         ["wrong_place"])
        self.assertEqual(self.classify("amount_lower", "3,000万元", "6,000万元",
                                       golds={"amount_upper": "6,000万元"}, preds={"amount_upper": "3,000万元"}),
                         ["bounds_swapped"])
        self.assertEqual(self.classify("stage", "终止", "完成"), ["stage_swap"])
        self.assertEqual(self.classify("stage", "进展", "完成"), ["stage_wrong"])
        self.assertEqual(self.classify("stage", "进展", None), ["stage_wrong"])
        self.assertEqual(self.classify("purpose", "注销", None), ["missed_text"])
        self.assertEqual(self.classify("purpose", "注销", "股权激励"), ["text_wrong"])
        self.assertEqual(self.classify("purpose", None, "股权激励"), ["extra_text"])
        self.assertEqual(self.classify("first_plan_date", "2024年10月8日", "2024年10月9日"), ["date_wrong"])
        self.assertEqual(self.classify("amount_upper", "6,000万元", "6,000万"), ["format_invalid"])

    def test_verification_failures_are_reported_even_when_the_value_is_right(self):
        answers = {"a": cells(amount_upper="6,000万元", price_cap="10元/股")}
        mine = cells(amount_upper="6,000万元", price_cap="10元/股")
        mine["amount_upper"] = {**mine["amount_upper"], "verified": False, "reason": "amount_upper 的原句未在指定页找到"}
        mine["price_cap"] = {**mine["price_cap"], "verified": False, "reason": "price_cap 的原句未在指定页找到"}
        detail = {"amount_upper": {"quote_pages": [3]}, "price_cap": {"quote_pages": []}}
        result = scoring.score({"a": {"cells": mine, "detail": detail, "status": "ok"}}, answers)
        self.assertEqual(result["overall"]["tp"], 2)
        self.assertEqual({error["field"]: error["kind"] for error in result["errors"]},
                         {"amount_upper": "page_wrong", "price_cap": "quote_unverified"})

    def test_severity_counts_follow_the_students_list(self):
        errors = [{"kind": "magnitude"}, {"kind": "missed_text"}, {"kind": "missed_text"}]
        defaults = {key: kind["default"] for key, kind in scoring.KIND.items()}
        self.assertEqual(scoring.severity(errors, defaults), {"fatal": 1, "serious": 0, "minor": 2})
        self.assertEqual(scoring.severity(errors, {**defaults, "missed_text": "fatal"})["fatal"], 3)
        self.assertEqual(scoring.severity(errors, {**defaults, "missed_text": "ignore"}),
                         {"fatal": 1, "serious": 0, "minor": 0})
        self.assertEqual(scoring.weighted({"fatal": 1, "serious": 2, "minor": 3}, 50), 38.0)

    def test_every_kind_has_a_type_for_the_error_page(self):
        self.assertTrue(all(kind["type"] in scoring.TYPES for kind in scoring.KIND.values()))
        self.assertTrue(all(kind["default"] in scoring.LEVELS for kind in scoring.KIND.values()))


class TrapTests(TestCase):
    fields: ClassVar = {**dict.fromkeys(FIELDS), "stage": {"value": "进展", "page": 1, "quote": "关于回购股份的进展公告"},
              "amount_lower": {"value": "3,000 万元", "page": 1, "quote": "不低于 3,000 万元"},
              "amount_upper": {"value": "6,000 万元", "page": 1, "quote": "不超过 6,000 万元"},
              "price_cap": {"value": "10元/股", "page": 2, "quote": "回购价格不超过 10元/股"}}

    def test_each_trap_changes_what_it_says(self):
        self.assertEqual(gold.make_trap("magnitude_zero", self.fields)["amount_lower"]["value"], "300 万元")
        self.assertEqual(gold.make_trap("magnitude_unit", self.fields)["amount_lower"]["value"], "3,000 亿元")
        swapped = gold.make_trap("bounds_swapped", self.fields)
        self.assertEqual((swapped["amount_lower"]["value"], swapped["amount_upper"]["value"]), ("6,000 万元", "3,000 万元"))
        self.assertEqual(gold.make_trap("stage_wrong", self.fields)["stage"]["value"], "实施结果")
        zero = gold.make_trap("zero_for_missing", self.fields)
        self.assertEqual(zero["repurchased_amount"]["value"], "0元")
        mismatch = gold.make_trap("quote_mismatch", self.fields)["price_cap"]
        self.assertEqual(mismatch["value"], "10元/股")
        self.assertNotIn("10元/股", mismatch["quote"])

    def test_trap_is_skipped_when_the_document_cannot_carry_it(self):
        empty = dict.fromkeys(FIELDS)
        for kind in gold.TRAP_LABELS:
            self.assertIsNone(gold.make_trap(kind, empty), kind)

    def test_shift_zero_keeps_commas_and_decimals(self):
        self.assertEqual(gold._shift_zero("1,000万元"), "100万元")
        self.assertEqual(gold._shift_zero("25,431,200.00元"), "2,543,120.00元")
        self.assertEqual(gold._shift_zero("1.5亿元"), "10.5亿元")


class HoldoutSplitTests(TestCase):
    def test_split_is_stable_and_about_a_quarter(self):
        ids = [f"12{index:08d}" for index in range(2000)]
        first = [silver.in_holdout(i, 7) for i in ids]
        self.assertEqual(first, [silver.in_holdout(i, 7) for i in ids])
        self.assertAlmostEqual(sum(first) / len(ids), 0.25, delta=0.04)
