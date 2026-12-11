"""评测和字段字典（工作流 01）接上的地方：选项字段的比较、批量运行按哪版字典抽、埋错例用合法选项。"""

from unittest import TestCase
from unittest.mock import patch

from backend.buyback import FIELDS
from backend.evals import gold, runner, scoring
from backend.evals.normalize import normalize, same
from backend.extraction import dictionary as dictionaries
from tests.evals_support import cells, result

RUN = {"prompt_version": "ref-options", "route": "buyback", "thinking": False, "dict_version": "",
       "variant": "", "params": {}}


class ChoiceValueTests(TestCase):
    def test_multi_choice_compares_regardless_of_order_or_shape(self):
        listed = normalize("funding_source", {"value": ["自有资金", "回购专项贷款"]})
        joined = normalize("funding_source", {"value": "回购专项贷款；自有资金"})
        self.assertEqual(listed, "回购专项贷款；自有资金")
        self.assertTrue(same(listed, joined))
        self.assertFalse(same(listed, normalize("funding_source", {"value": ["自有资金"]})))
        self.assertIsNone(normalize("purpose", {"value": []}))
        self.assertEqual(normalize("stage", {"value": "进展"}), "进展")

    def test_a_missing_option_is_scored_as_wrong_not_as_right(self):
        answers = {"a": {**dict.fromkeys(FIELDS), "funding_source": {"value": "自有资金；回购专项贷款", "page": 1, "quote": "x"}}}
        predicted = {**dict.fromkeys(FIELDS), "funding_source": {"value": ["自有资金"], "page": 1, "quote": "x", "verified": True}}
        found = scoring.score({"a": {"cells": predicted, "status": "ok"}}, answers)
        self.assertEqual([error["kind"] for error in found["errors"]], ["text_wrong"])
        both = {**predicted, "funding_source": {**predicted["funding_source"], "value": ["回购专项贷款", "自有资金"]}}
        self.assertEqual(scoring.score({"a": {"cells": both, "status": "ok"}}, answers)["overall"]["tp"], 1)

    def test_prefill_and_trap_keep_choices_legal(self):
        self.assertEqual(gold.strip_cell({"value": ["自有资金", "自筹资金"], "page": 1, "quote": "x"})["value"],
                         "自有资金；自筹资金")
        options = ["预案", "股东大会决议", "进展", "完成", "终止"]
        for current in options:
            other = gold.other_stage(current, options)
            self.assertIn(other, options)
            self.assertNotEqual(other, current)
        self.assertEqual(gold.other_stage("进展"), "实施结果")  # 没有选项时沿用抄原文的写法
        fields = {**dict.fromkeys(FIELDS), "stage": {"value": "进展", "page": 1, "quote": "进展公告"}}
        self.assertIn(gold.make_trap("stage_wrong", fields, options)["stage"]["value"], options)


class RunnerDictionaryTests(TestCase):
    def test_base_run_lets_the_service_pick_the_dictionary_bound_to_the_prompt(self):
        with patch.object(runner.extraction, "extract_announcement",
                          return_value=result("demo-1", cells(stage="进展"))) as extract:
            runner._extract(RUN, "demo-1", None)
        self.assertIsNone(extract.call_args.kwargs["dictionary_version"])
        with patch.object(runner.extraction, "extract_announcement",
                          return_value=result("demo-1", cells(stage="进展"))) as extract:
            runner._extract({**RUN, "dict_version": "v3"}, "demo-1", None)
        self.assertEqual(extract.call_args.kwargs["dictionary_version"], "v3")
        self.assertTrue(extract.call_args.kwargs["stream"])  # 流式才量得到首字延迟

    def test_paraphrase_run_uses_the_same_dictionary_as_the_base_run(self):
        suggested = dictionaries.get(dictionaries.SUGGESTED)
        with patch.object(runner.extraction, "announcement_pages", return_value=["第一页"]), \
                patch.object(runner.dictionaries, "for_prompt", return_value=suggested) as bound, \
                patch.object(runner.extraction, "extract_pages",
                             return_value=result("demo-1", cells(stage="进展"))) as extract:
            runner._extract({**RUN, "variant": "reorder"}, "demo-1", "换了说法的提示词")
        bound.assert_called_once_with("ref-options")
        self.assertIs(extract.call_args.kwargs["dictionary"], suggested)
        self.assertEqual(extract.call_args.args[1], "换了说法的提示词")
        self.assertFalse(extract.call_args.kwargs["save"])
