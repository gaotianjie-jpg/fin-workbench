"""第 5 课的关键功能：错例按"字段 × 哪种错"归类；改动前后的对比表和它的提示。要数据库。"""

from datetime import date
from unittest.mock import patch

from psycopg.types.json import Jsonb

from backend.buyback import FIELDS
from backend.common import effects, prompts
from backend.evals import cards, compare, gold, runner, samples, scoring
from tests.evals_support import DatabaseCase, cells, result

BEFORE = date(2002, 1, 1)
ANSWER = {"stage": "进展", "purpose": "注销", "amount_lower": "3,000万元", "amount_upper": "6,000万元"}


class Lesson05Tests(DatabaseCase):
    def setUp(self):
        super().setUp()
        self.clean_evals()
        self.ids = self.announcements(10)
        self.as_app()
        patcher = patch.object(runner, "_detail", return_value={})
        patcher.start()
        self.addCleanup(patcher.stop)
        samples.draw_gold(seed=1, before=BEFORE, quota={"progress": 4}, conn=self.conn)
        self.gold_ids = [item["announcement_id"] for item in samples.set_items(samples.GOLD, self.conn)]
        with self.extracting(lambda version, i: ANSWER):
            gold.prefill()
        for announcement_id in self.gold_ids:
            for name in FIELDS:
                gold.review(announcement_id, name, "confirm", conn=self.conn)
        self.silver_ids = [i for i in self.ids if i not in self.gold_ids]
        for announcement_id in self.silver_ids:
            self.conn.execute("INSERT INTO eval_silver (announcement_id, split, fields) VALUES (%s, 'daily', %s)",
                              (announcement_id, Jsonb(cells(**ANSWER))))
        for version in ("t1", "t2"):
            prompts.save("buyback_extract", f"测试用提示词 {version}，输出 JSON", version=version, conn=self.conn)

    def extracting(self, values_for, cost="0.001"):
        def extract(run, announcement_id, body):
            return result(announcement_id, cells(**values_for(run["prompt_version"], announcement_id)), cost=cost)
        return patch.object(runner, "_extract", side_effect=extract)

    def test_errors_are_grouped_by_field_and_kind_with_the_cases_behind_them(self):
        def values(version, announcement_id):
            if announcement_id in self.gold_ids[:2]:
                return {**ANSWER, "amount_upper": "6,000亿元"}          # 数量级错，致命
            if announcement_id in self.silver_ids[:3]:
                return {**ANSWER, "purpose": None}                      # 漏抽用途，一般
            return ANSWER
        with self.extracting(values):
            card = cards.baseline("t1", lesson=None)
        found = compare.error_cases(card["id"], conn=self.conn)
        self.assertEqual(found["total"], 5)
        self.assertEqual([(g["label"], g["kind"], g["count"], g["gold"], g["silver"]) for g in found["groups"]],
                         [("用途", "missed_text", 3, 0, 3), ("金额上限", "magnitude", 2, 2, 0)])
        self.assertEqual(found["levels"], {"fatal": 2, "serious": 0, "minor": 3})
        self.assertEqual(found["types"], [{"type": "漏抽", "count": 3}, {"type": "单位或数量级错", "count": 2}])
        case = found["groups"][1]["cases"][0]
        self.assertEqual((case["set"], case["got_cell"]["value"], case["answer_cell"]["value"]),
                         ("金标", "6,000亿元", "6,000万元"))
        self.assertIn(case["announcement_id"], self.gold_ids)
        # 学员把"漏抽用途"升成致命，归类页跟着变。
        scoring.save_levels([{"key": "missed_text", "level": "fatal"}], conn=self.conn)
        self.assertEqual(compare.error_cases(card["id"], conn=self.conn)["levels"]["fatal"], 5)
        self.assertEqual(compare.error_cases(conn=self.conn)["card"]["id"], card["id"])  # 不给编号取最新

    def test_compare_marks_better_worse_and_warns_about_fitting_the_gold_set(self):
        def values(version, announcement_id):
            if version == "t1":      # 旧版：金标、银标上都把用途抄错
                return {**ANSWER, "purpose": "股权激励"}
            if announcement_id in self.gold_ids:   # 新版：金标全对
                return ANSWER
            return {**ANSWER, "purpose": "股权激励"}   # 银标上没变
        with self.extracting(values):
            outcome = compare.run_compare("t1", "t2", lesson=5)
        self.assertIsNone(outcome["stopped"])
        rows = {row["name"]: row for row in outcome["rows"]}
        self.assertAlmostEqual(rows["金标 F1"]["base"], 0.75)
        self.assertEqual((rows["金标 F1"]["new"], rows["金标 F1"]["verdict"]), (1.0, "变好"))
        self.assertEqual((rows["银标 F1"]["delta"], rows["银标 F1"]["verdict"]), (0, "持平"))
        self.assertEqual((rows["一般错误条数"]["base"], rows["一般错误条数"]["new"], rows["一般错误条数"]["verdict"]),
                         (10, 6, "变好"))
        self.assertTrue(any("硬凑" in flag["text"] for flag in outcome["flags"]))
        self.assertEqual(outcome["kinds"][0], {"kind": "text_wrong", "label": "用途或资金来源和答案不一致",
                                               "type": "选项错", "base": 10, "new": 6, "delta": -4})
        text = outcome["markdown"]
        self.assertIn("| 金标 F1 | 75.0% | 100.0% | +25.0 个百分点 | 变好 |", text)
        self.assertIn("硬凑", text)
        self.assertNotIn("原文写着", text)  # 表里不带原句
        metrics = effects.read(lesson=5, conn=self.conn)
        gold_f1 = next(item for item in metrics if item["metric"] == "金标 F1")
        self.assertEqual([(float(p["value"]), p["version"], p["note"]) for p in gold_f1["history"][:2]],
                         [(100.0, "t2/buyback", "改之后"), (75.0, "t1/buyback", "改之前")])

    def test_fatal_increase_and_cost_jump_are_flagged(self):
        def values(version, announcement_id):
            if version == "t2" and announcement_id == self.gold_ids[0]:
                return {**ANSWER, "amount_upper": "6,000亿元"}
            return ANSWER
        with self.extracting(values, cost="0.001"):
            cards.baseline("t1", lesson=None)
        with self.extracting(values, cost="0.002"):
            cards.baseline("t2", lesson=None)
        outcome = compare.compare("t1", "t2", conn=self.conn)
        rows = {row["name"]: row for row in outcome["rows"]}
        self.assertEqual((rows["致命错误条数"]["delta"], rows["致命错误条数"]["verdict"]), (1, "变坏"))
        self.assertEqual(rows["单份费用（美元）"]["verdict"], "变坏")
        tones = [flag["tone"] for flag in outcome["flags"]]
        self.assertEqual(tones[0], "bad")
        self.assertTrue(any("不许增" in flag["text"] for flag in outcome["flags"]))
        self.assertTrue(any("20%" in flag["text"] for flag in outcome["flags"]))

    def test_rerun_of_the_base_gives_the_noise_and_small_gains_do_not_count(self):
        runs = {"n": 0}

        def values(version, announcement_id):
            # t1 第一遍错一格，再跑一遍全对：两遍之间的波动；t2 也全对。
            if version == "t1" and runs["n"] == 0 and announcement_id == self.gold_ids[0]:
                return {**ANSWER, "stage": "完成"}
            return ANSWER
        with self.extracting(values):
            cards.baseline("t1", lesson=None)
            runs["n"] = 1
            outcome = compare.run_compare("t1", "t2", rerun_base=True, lesson=None)
        self.assertIsNotNone(outcome["rerun"])
        self.assertAlmostEqual(outcome["noise"], 1 - 0.9375)
        self.assertEqual(outcome["rows"][0]["delta"], 0)  # 最新一遍 t1 和 t2 一样
        self.assertTrue(any("波动" in flag["text"] for flag in outcome["flags"]))
        self.assertIn("另一遍", outcome["markdown"])

    def test_missing_version_is_reported_not_run(self):
        outcome = compare.compare("t1", "t2", conn=self.conn)
        self.assertEqual(outcome["missing"], ["t1/buyback", "t2/buyback"])
        self.assertEqual(outcome["rows"], [])
