"""第 4 课的关键功能：错误分级清单、四种自动核查的一批、和人对表、待审池、评委偏差。要数据库。"""

from datetime import date
from unittest.mock import patch

from backend.common import effects, feedback, llm, prompts
from backend.evals import checks, gold, runner, samples, scoring, variants
from tests.evals_support import DatabaseCase, cells, result

BEFORE = date(2002, 1, 1)
ANSWER = {"stage": "进展", "purpose": "注销", "amount_lower": "3,000万元", "amount_upper": "6,000万元"}
REWORDED = "换了说法的提示词。" * 300 + " first_plan_date stage purpose funding_source amount_lower amount_upper price_cap repurchased_amount JSON"


def lenient(announcement_id, cells_, *, judge_route, prompt_version="ref", attempts=3):
    """替身评委：什么都判对，只有金额上限是 9,999万元 的判错。"""
    verdicts = {name: {"passed": not (cell and cell["value"] == "9,999万元"), "answered": True,
                       "reason": "和原文不符" if cell and cell["value"] == "9,999万元" else "", "basis": "原文"}
                for name, cell in cells_.items()}
    return verdicts, {"cost_usd": 0.0005, "total_ms": 1500, "input_tokens": 900, "output_tokens": 100,
                      "model": f"{judge_route} 背后的模型"}


class Lesson04Tests(DatabaseCase):
    def setUp(self):
        super().setUp()
        self.clean_evals()
        self.ids = self.announcements(12)
        self.as_app()
        # 用这次测试专有的提示词版本：库里别人存过的改写稿不会被碰上。
        self.version = f"t{self.tag}"
        prompts.save("buyback_extract", "测试用的提示词，输出 JSON", version=self.version, conn=self.conn)
        samples.draw_pool(size=100, seed=1, before=BEFORE, conn=self.conn)
        for patcher in (patch.object(runner, "_detail", return_value={}),
                        patch.object(checks, "judge_doc", side_effect=lenient),
                        patch.object(variants.llm, "chat", return_value=llm.LLMResult(
                            text=REWORDED, route="qwen-flash", purpose="eval_reword", trace_id="t"))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def extract(self, run, announcement_id, body):
        """第一份的金额上限抽错；换说法时第二份的用途变了；再抽一遍时第三份的阶段变了。"""
        self.bodies.append(body)
        order = self.batch_ids.index(announcement_id) if announcement_id in self.batch_ids else -1
        values = dict(ANSWER)
        if order == 0:
            values["amount_upper"] = "9,999万元"
        if order == 1 and run["variant"]:
            values["purpose"] = "股权激励"
        if order == 2 and run["label"] == "twice":
            values["stage"] = "完成"
        return result(announcement_id, cells(**values), cost="0.002", total_ms=3000)

    def run_batch(self, size=4):
        self.bodies = []
        self.batch_ids = checks.pick_new(size, self.conn)
        with patch.object(runner, "_extract", side_effect=self.extract):
            return checks.run_checks(prompt_version=self.version, route="buyback", size=size, lesson=4)

    def test_levels_start_from_suggestions_and_every_save_is_a_new_version(self):
        first = scoring.read_levels(self.conn)
        self.assertEqual(first["version"], 0)
        self.assertEqual({item["key"]: item["level"] for item in first["items"]}["magnitude"], "fatal")
        saved = scoring.save_levels([{"key": "missed_text", "level": "fatal", "note": "下游按用途筛选会漏"}],
                                    conn=self.conn)
        self.assertEqual(saved["version"], 1)
        mine = {item["key"]: item for item in saved["items"]}
        self.assertEqual((mine["missed_text"]["level"], mine["missed_text"]["note"]), ("fatal", "下游按用途筛选会漏"))
        self.assertEqual(mine["magnitude"]["level"], "fatal")  # 没提到的沿用
        again = scoring.save_levels([{"key": "missed_text", "level": "minor", "note": ""}], conn=self.conn)
        self.assertEqual(again["version"], 2)
        self.assertEqual(scoring.level_map(self.conn)["missed_text"], "minor")
        kept = self.conn.execute("SELECT count(DISTINCT list_version) AS n FROM eval_error_levels").fetchone()["n"]
        self.assertEqual(kept, 2)
        with self.assertRaises(ValueError):
            scoring.save_levels([{"key": "没有这种错", "level": "fatal"}], conn=self.conn)

    def test_a_batch_runs_all_four_checks_and_reports_their_cost(self):
        found = self.run_batch()
        self.assertEqual((found["status"], found["stopped"]), ("finished", None))
        summary = found["summary"]
        self.assertEqual(summary["docs"], 4)
        flagged = {name: check["flagged"] for name, check in summary["checks"].items()}
        self.assertEqual(flagged, {"rules": 0, "twice": 1, "judge": 1, "paraphrase": 1})
        self.assertEqual({check["tested"] for check in summary["checks"].values()}, {32})
        self.assertEqual(summary["stable"]["paraphrase"]["cells"], 16)  # 每份 4 个有值格
        self.assertAlmostEqual(summary["stable"]["paraphrase"]["rate"], 15 / 16)
        self.assertAlmostEqual(summary["stable"]["twice"]["rate"], 15 / 16)
        self.assertEqual(summary["checks"]["rules"]["extra_cost_per_doc_usd"], 0)
        self.assertAlmostEqual(summary["checks"]["twice"]["extra_cost_per_doc_usd"], 0.002)
        self.assertAlmostEqual(summary["checks"]["judge"]["extra_cost_per_doc_usd"], 0.0005)
        self.assertAlmostEqual(summary["checks"]["judge"]["extra_seconds_per_doc"], 1.5)
        # 换说法那一遍发的是改写稿加"倒着排字段"的补充，不是原提示词。
        changed = [body for body in self.bodies if body]
        self.assertEqual(len(changed), 4)
        self.assertTrue(all(body.startswith("换了说法的提示词") and "repurchased_amount、price_cap" in body
                            for body in changed))
        reasons = {row["check_type"]: row["reason"] for row in
                   self.conn.execute("SELECT check_type, reason FROM eval_check_results WHERE NOT passed AND field <> ''")}
        self.assertIn("股权激励", reasons["paraphrase"])
        self.assertIn("完成", reasons["twice"])
        metrics = {item["metric"]: item["latest"]["value"] for item in effects.read(lesson=4, conn=self.conn)}
        self.assertEqual(float(metrics["换说法后输出不变的比例"]), 93.8)
        self.assertIn("模型当评委每份多花的钱", metrics)
        self.assertIn("跑两遍比一致每份多花的时间", metrics)

    def test_reconcile_counts_misses_and_false_alarms_against_the_human(self):
        found = self.run_batch()
        first, second, third = self.batch_ids[:3]
        context = {"eval_batch": str(found["batch_id"]), "prompt_version": self.version, "model": "示例模型"}

        def judge(announcement_id, name, verdict, note=None):
            feedback.record(checks.FEEDBACK_TYPE, announcement_id, verdict, field=name, note=note,
                            context={**context, "value": ANSWER.get(name)}, conn=self.conn)

        judge(first, "amount_upper", "wrong", "值不对")      # 评委也判错：一致
        judge(first, "amount_lower", "wrong", "单位或数量级错")  # 四种都放行：漏放
        judge(second, "purpose", "right")                    # 换说法标了可疑：误报
        judge(third, "stage", "wrong")                       # 先点错
        judge(third, "stage", "right")                       # 又改判成对：以最后一次为准，跑两遍那格是误报
        outcome = checks.reconcile(found["batch_id"], lesson=4, conn=self.conn)
        self.assertEqual((outcome["judged_cells"], outcome["human_cells"], outcome["wrong_cells"]), (4, 4, 2))
        rows = {row["check"]: row for row in outcome["rows"]}
        self.assertEqual((rows["judge"]["agree"], rows["judge"]["missed"], rows["judge"]["false_alarm"]), (3, 1, 0))
        self.assertEqual(rows["judge"]["caught"], 1)
        self.assertEqual((rows["rules"]["missed"], rows["rules"]["rate"]), (2, 0.5))
        self.assertEqual((rows["paraphrase"]["false_alarm"], rows["paraphrase"]["missed"]), (1, 2))
        self.assertEqual(rows["twice"]["false_alarm"], 1)
        self.assertEqual((rows["any"]["missed"], rows["any"]["false_alarm"]), (1, 2))
        kinds = [(item["kind"], item["check"], item["label"]) for item in outcome["disagreements"]]
        self.assertEqual(kinds[0][0], "漏放")  # 漏放排前面
        self.assertIn(("误报", "paraphrase", "用途"), kinds)
        self.assertIn(("漏放", "judge", "金额下限"), kinds)
        metrics = {item["metric"]: item["latest"] for item in effects.read(lesson=4, conn=self.conn)}
        self.assertEqual(metrics["模型当评委和人判断一致的比例"]["value"], 75)
        self.assertEqual(metrics["模型当评委和人判断一致的比例"]["sample_size"], 4)
        # 对表页给学员判的那一份：带着这一批的上下文，不带核查结论。
        shown = checks.reconcile_doc(found["batch_id"], third, self.conn)
        self.assertEqual(shown["context"]["eval_batch"], str(found["batch_id"]))
        self.assertEqual({cell["field"]: cell["verdict"] for cell in shown["cells"]}["stage"], "right")
        self.assertNotIn("passed", str(shown))

    def test_wrong_clicks_land_in_the_pending_pool(self):
        self.conn.execute("RESET ROLE")
        self.conn.execute("ALTER TABLE feedback DISABLE TRIGGER USER")
        self.conn.execute("DELETE FROM feedback")
        self.conn.execute("ALTER TABLE feedback ENABLE TRIGGER USER")
        self.as_app()
        one, two = self.ids[:2]
        common = {"prompt_version": "v1", "model": "示例模型"}
        feedback.record(checks.FEEDBACK_TYPE, one, "wrong", field="amount_upper", note="单位或数量级错",
                        context={**common, "value": "6,000亿元"}, role="compliance", conn=self.conn)
        feedback.record(checks.FEEDBACK_TYPE, one, "wrong", field="stage", context=common, conn=self.conn)
        feedback.record(checks.FEEDBACK_TYPE, two, "wrong", field="stage", context=common, conn=self.conn)
        feedback.record(checks.FEEDBACK_TYPE, two, "right", field="stage", context=common, conn=self.conn)  # 改判
        feedback.record("qa_answer", "7", "wrong", conn=self.conn)  # 别的对象不进这个池
        pool = checks.pending_pool(conn=self.conn)
        self.assertEqual((pool["wrong"], pool["judged"]), (2, 3))
        # 第 2 课"抽查 10 份"点的错记在另一种对象上（一次调用），公告编号在 context 里，也进池。
        feedback.record("buyback_run_field", "9001", "wrong", field="purpose",
                        context={**common, "announcement_id": two, "value": "注销"}, conn=self.conn)
        with_run = checks.pending_pool(conn=self.conn)
        self.assertEqual((with_run["wrong"], with_run["judged"]), (3, 4))
        self.assertEqual((with_run["items"][0]["announcement_id"], with_run["items"][0]["source"],
                          with_run["items"][0]["title"]), (two, "抽查 10 份", "关于回购公司股份的进展公告"))
        newest = pool["items"][0]
        self.assertEqual((newest["announcement_id"], newest["label"], newest["source"]), (one, "阶段", "核验页"))
        last = pool["items"][1]
        self.assertEqual((last["value"], last["prompt_version"], last["model"], last["role"], last["note"]),
                         ("6,000亿元", "v1", "示例模型", "compliance", "单位或数量级错"))
        self.assertEqual(pool["by_field"], [{"name": "阶段", "count": 1}, {"name": "金额上限", "count": 1}])
        self.assertEqual({item["name"] for item in pool["by_reason"]}, {"单位或数量级错", "没写原因"})
        self.assertEqual(pool["by_version"], [{"name": "v1/示例模型", "count": 2}])

    def test_judge_bias_matrix_separates_own_family_from_others(self):
        samples.draw_gold(seed=1, before=BEFORE, quota={"progress": 4}, conn=self.conn)
        gold_ids = [item["announcement_id"] for item in samples.set_items(samples.GOLD, self.conn)]
        with patch.object(runner, "_extract", side_effect=lambda run, i, body: result(i, cells(**ANSWER))):
            gold.prefill()
        for announcement_id in gold_ids:
            for name in ("first_plan_date", "funding_source", "price_cap", "repurchased_amount", *ANSWER):
                gold.review(announcement_id, name, "confirm", conn=self.conn)
        runs = []
        for route, upper in (("buyback", "6,000万元"), ("buyback-deepseek", "9,999万元")):
            with patch.object(runner, "_extract",
                              side_effect=lambda run, i, body, upper=upper: result(i, cells(**{**ANSWER, "amount_upper": upper}))):
                runs.append(runner.run(runner.RunSpec(sample_set="gold", prompt_version="ref", route=route))["run_id"])

        def partial(announcement_id, cells_, *, judge_route, **rest):
            """千问评委放过一切；DeepSeek 评委能看出 9,999万元 是错的。"""
            verdicts, usage = lenient(announcement_id, cells_, judge_route=judge_route)
            if judge_route == "buyback":
                verdicts = {name: {**verdict, "passed": True} for name, verdict in verdicts.items()}
            return verdicts, usage

        with patch.object(checks, "judge_doc", side_effect=partial):
            found = checks.judge_bias(author_runs=runs, judges=["buyback", "buyback-deepseek"], limit=3)
        self.assertEqual(found["summary"]["docs"], 3)
        matrix = {(row["judge"], row["author"]): row for row in found["summary"]["matrix"]}
        self.assertEqual(len(matrix), 4)
        own, other = matrix[("buyback", "buyback")], matrix[("buyback", "buyback-deepseek")]
        self.assertTrue(own["same_family"])
        self.assertFalse(other["same_family"])
        self.assertEqual((other["pass_rate"], other["missed"], other["with_truth"]), (1.0, 3, 24))
        self.assertAlmostEqual(other["true_rate"], 21 / 24)
        strict = matrix[("buyback-deepseek", "buyback-deepseek")]
        self.assertEqual((strict["missed"], strict["false_alarm"]), (0, 0))
        self.assertAlmostEqual(strict["pass_rate"], 21 / 24)
        self.assertEqual(own["true_rate"], 1.0)
