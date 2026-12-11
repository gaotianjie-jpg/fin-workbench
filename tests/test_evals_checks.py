"""四种自动核查里不用数据库的部分：程序规则、评委回答的解析、评委选哪一家。"""

from decimal import Decimal
from unittest import TestCase
from unittest.mock import patch

from backend.common import llm
from backend.common.prompts import Prompt
from backend.evals import checks
from tests.evals_support import cells

NOTICE = {"title": "关于回购公司股份的进展公告", "announced_on": "2024-06-03"}


class RuleCheckTests(TestCase):
    def failed(self, evidence, announcement=NOTICE, errors=()):
        outcome = checks.rule_check(evidence, errors, announcement)
        return {name: item["reason"] for name, item in outcome.items() if not item["passed"]}

    def test_clean_document_passes_and_empty_cells_are_not_flagged(self):
        evidence = cells(stage="进展", amount_lower="3,000万元", amount_upper="6,000万元",
                         repurchased_amount="2,543万元", first_plan_date="2024年5月8日")
        self.assertEqual(self.failed(evidence), {})
        self.assertEqual(self.failed(cells()), {})

    def test_program_verification_failure_is_carried_over(self):
        evidence = cells(amount_upper="6,000万元")
        evidence["amount_upper"] = {**evidence["amount_upper"], "verified": False, "reason": "原句未在指定页找到"}
        self.assertEqual(self.failed(evidence), {"amount_upper": "原句未在指定页找到"})

    def test_consistency_rules(self):
        self.assertIn("repurchased_amount", self.failed(cells(amount_upper="6,000万元", repurchased_amount="7,000万元")))
        self.assertEqual(set(self.failed(cells(amount_lower="6,000万元", amount_upper="3,000万元"))),
                         {"amount_lower", "amount_upper"})
        self.assertIn("amount_lower", self.failed(cells(amount_lower="0元")))
        self.assertIn("first_plan_date", self.failed(cells(first_plan_date="2024年6月4日")))
        self.assertEqual(self.failed(cells(first_plan_date="2024年6月3日")), {})
        self.assertIn("price_cap", self.failed(cells(price_cap="十元")))

    def test_stage_must_match_a_word_in_the_title(self):
        self.assertIn("stage", self.failed(cells(stage="实施结果")))
        both = {"title": "关于提前终止回购公司股份暨回购实施结果的公告", "announced_on": "2024-06-03"}
        self.assertEqual(self.failed(cells(stage="实施结果"), both), {})
        self.assertEqual(self.failed(cells(stage="终止"), both), {})
        self.assertIn("stage", self.failed(cells(stage="进展"), both))
        self.assertEqual(self.failed(cells(stage="说不上来的写法")), {})  # 认不出的写法不乱报

    def test_stage_class(self):
        self.assertEqual(checks.stage_class("期限届满"), "completion")
        self.assertEqual(checks.stage_class("首次回购"), "progress")
        self.assertIsNone(checks.stage_class(None))


class JudgeTests(TestCase):
    def setUp(self):
        prompt = Prompt("buyback_judge", "ref", "评委提示词，输出 JSON", "file")
        for patcher in (patch.object(checks.prompts, "get", return_value=prompt),
                        patch.object(checks.extraction, "announcement_pages",
                                     return_value=["第一页\n回购不超过 6,000 万元"]),
                        patch.object(checks.time, "sleep")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def answer(self, data):
        return llm.LLMResult(text="", route="deepseek-flash", purpose="eval_judge", trace_id="t", data=data,
                             model="示例评委", cost_usd=Decimal("0.0005"), total_ms=1500,
                             input_tokens=900, output_tokens=120)

    def test_verdicts_are_parsed_per_field_and_missing_ones_do_not_pass(self):
        data = {"amount_upper": {"verdict": "对", "reason": "和原文一致", "basis": "回购不超过 6,000 万元"},
                "stage": {"verdict": "错", "reason": "标题是进展", "basis": "关于回购的进展公告"},
                "purpose": "对"}
        with patch.object(checks.llm, "chat", return_value=self.answer(data)) as chat:
            verdicts, usage = checks.judge_doc("demo-1", cells(amount_upper="6,000万元"), judge_route="deepseek-flash")
        self.assertTrue(verdicts["amount_upper"]["passed"])
        self.assertEqual(verdicts["amount_upper"]["basis"], "回购不超过 6,000 万元")
        self.assertFalse(verdicts["stage"]["passed"])
        self.assertFalse(verdicts["purpose"]["passed"])  # 形状不对，等于没判
        self.assertFalse(verdicts["price_cap"]["answered"])
        self.assertEqual((usage["cost_usd"], usage["total_ms"], usage["model"]), (0.0005, 1500, "示例评委"))
        options = chat.call_args.kwargs
        self.assertEqual((options["route"], options["purpose"], options["json_mode"]), ("deepseek-flash", "eval_judge", True))
        sent = chat.call_args.args[0][1]["content"]
        self.assertIn("6,000万元", sent)
        self.assertNotIn("verified", sent)  # 评委只看值、原句、页码

    def test_judge_retries_bad_answers_then_gives_up(self):
        with patch.object(checks.llm, "chat", side_effect=llm.LLMBadResponse("模型没有按要求输出 JSON")) as chat, \
                self.assertRaises(llm.LLMBadResponse):
            checks.judge_doc("demo-1", cells(), judge_route="deepseek-flash")
        self.assertEqual(chat.call_count, 3)

    def test_judge_comes_from_the_other_family(self):
        self.assertEqual(checks.default_judge("buyback"), "deepseek-flash")
        self.assertEqual(checks.default_judge("qwen-max"), "deepseek-flash")
        self.assertEqual(checks.default_judge("buyback-deepseek"), "qwen-flash")
