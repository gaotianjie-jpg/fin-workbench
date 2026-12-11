"""第 6 课的关键功能：候选各跑几遍出对比、按权重排序、换主力模型只改配置里的一行。"""

from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from psycopg.types.json import Jsonb

from backend.buyback import FIELDS
from backend.common import effects
from backend.evals import config, gold, runner, samples, selection, switch
from tests.evals_support import DatabaseCase, cells, result

BEFORE = date(2002, 1, 1)
ANSWER = {"stage": "进展", "purpose": "注销", "amount_lower": "3,000万元", "amount_upper": "6,000万元"}
REPO = Path(__file__).resolve().parents[1]
CONFIG = """# 注释
model_list:
  - model_name: buyback
    litellm_params:
      model: dashscope/qwen3.7-plus  # 主力
      api_key: os.environ/DASHSCOPE_API_KEY
  - model_name: qwen-plus
    litellm_params:
      model: dashscope/qwen3.7-plus
      api_key: os.environ/DASHSCOPE_API_KEY
  - model_name: deepseek-flash
    litellm_params:
      model: dashscope/deepseek-v4.1-flash
      api_key: os.environ/DASHSCOPE_API_KEY

general_settings:
  master_key: os.environ/LITELLM_MASTER_KEY
"""


class SwitchTests(TestCase):
    def test_only_the_main_routes_model_line_changes(self):
        changed, old, new = switch.switch(CONFIG, "deepseek-flash")
        self.assertEqual((old, new), ("dashscope/qwen3.7-plus", "dashscope/deepseek-v4.1-flash"))
        before, after = CONFIG.split("\n"), changed.split("\n")
        different = [index for index, (a, b) in enumerate(zip(before, after, strict=True)) if a != b]
        self.assertEqual(different, [4])
        self.assertEqual(after[4], "      model: dashscope/deepseek-v4.1-flash  # 主力")
        self.assertEqual(switch.routes(changed)["qwen-plus"][0], "dashscope/qwen3.7-plus")  # 候选不受连带
        self.assertEqual(switch.switch(changed, "qwen-plus")[0], CONFIG)  # 换回来一字不差

    def test_same_model_is_a_no_op_and_bad_routes_are_refused(self):
        self.assertEqual(switch.switch(CONFIG, "qwen-plus")[0], CONFIG)
        for route in ("buyback", "没有这条"):
            with self.assertRaises(switch.SwitchError):
                switch.switch(CONFIG, route)

    def test_shared_settings_must_be_split_first(self):
        shared = CONFIG.replace("    litellm_params:\n      model: dashscope/qwen3.7-plus  # 主力\n"
                                "      api_key: os.environ/DASHSCOPE_API_KEY\n",
                                "    litellm_params: &qwen_plus\n      model: dashscope/qwen3.7-plus\n"
                                "      api_key: os.environ/DASHSCOPE_API_KEY\n", 1)
        with self.assertRaises(switch.SwitchError) as raised:
            switch.switch(shared, "deepseek-flash")
        self.assertIn("共用", str(raised.exception))

    def test_file_is_rewritten_in_place(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "config.yaml"
            path.write_text(CONFIG, encoding="utf-8")
            inode = path.stat().st_ino
            preview = switch.switch_file(path, "deepseek-flash", dry_run=True)
            self.assertEqual((preview["changed"], preview["line"]), (True, 5))
            self.assertEqual(path.read_text(encoding="utf-8"), CONFIG)
            done = switch.switch_file(path, "deepseek-flash")
            self.assertTrue(done["changed"])
            self.assertEqual(path.stat().st_ino, inode)  # 同一个文件，挂进容器的那份跟着变
            self.assertIn("model: dashscope/deepseek-v4.1-flash  # 主力", path.read_text(encoding="utf-8"))
            self.assertFalse(switch.switch_file(path, "deepseek-flash")["changed"])

    def test_repository_config_keeps_every_route_separate(self):
        text = (REPO / "infra/litellm/config.yaml").read_text(encoding="utf-8")
        found = switch.routes(text)
        self.assertEqual(set(found), set(config.ROUTES))
        self.assertTrue(all(model for model, _line in found.values()), "有路由还在共用设置（YAML 锚点）")
        self.assertNotIn("&", "".join(line for line in text.split("\n") if not line.lstrip().startswith("#")))
        self.assertEqual(found["buyback"][0], found["qwen-plus"][0])  # 退回主力靠 qwen-plus 指着原来那款
        for candidate in config.CANDIDATES:
            self.assertIn(candidate["route"], found)
            switch.switch(text, candidate["route"])


class RankTests(TestCase):
    rows = (
        {"key": "a", "label": "甲", "gold_f1": 0.90, "cost_per_doc_usd": 0.010, "total_ms_p50": 9000, "spread": 0.01, "fatal": 0},
        {"key": "b", "label": "乙", "gold_f1": 0.88, "cost_per_doc_usd": 0.001, "total_ms_p50": 3000, "spread": 0.03, "fatal": 0},
        {"key": "c", "label": "丙", "gold_f1": 0.95, "cost_per_doc_usd": 0.005, "total_ms_p50": 5000, "spread": 0.02, "fatal": 2},
        {"key": "d", "label": "丁", "gold_f1": None, "cost_per_doc_usd": None, "total_ms_p50": None, "spread": None, "fatal": None},
    )

    def order(self, **weights):
        zero = dict.fromkeys(selection.DEFAULT_WEIGHTS, 0)
        return [item["key"] for item in selection.rank(list(self.rows), {**zero, **weights})["ranking"]]

    def test_weights_change_the_order_and_fatal_errors_go_last(self):
        self.assertEqual(self.order(effect=100), ["a", "b", "c"])     # 丙分最高，但有致命错误，垫底
        self.assertEqual(self.order(cost=100), ["b", "a", "c"])
        self.assertEqual(self.order(latency=100), ["b", "a", "c"])
        self.assertEqual(self.order(stability=100), ["a", "b", "c"])
        ranked = selection.rank(list(self.rows))
        self.assertEqual(ranked["skipped"], ["丁"])                    # 没跑完的不参加排序
        self.assertEqual([item["rank"] for item in ranked["ranking"]], [1, 2, 3])
        self.assertFalse(ranked["ranking"][-1]["passed"])

    def test_scores_are_between_zero_and_a_hundred(self):
        for item in selection.rank(list(self.rows))["ranking"]:
            self.assertTrue(0 <= item["score"] <= 100)


class SelectionDatabaseTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        self.clean_evals()
        self.ids = self.announcements(9)
        self.as_app()
        patcher = patch.object(runner, "_detail", return_value={})
        patcher.start()
        self.addCleanup(patcher.stop)
        samples.draw_gold(seed=1, before=BEFORE, quota={"progress": 4}, conn=self.conn)
        self.gold_ids = [item["announcement_id"] for item in samples.set_items(samples.GOLD, self.conn)]
        with patch.object(runner, "_extract", side_effect=lambda run, i, body: result(i, cells(**ANSWER))):
            gold.prefill()
        for announcement_id in self.gold_ids:
            for name in FIELDS:
                gold.review(announcement_id, name, "confirm", conn=self.conn)
        for announcement_id in (i for i in self.ids if i not in self.gold_ids):
            self.conn.execute("INSERT INTO eval_silver (announcement_id, split, fields) VALUES (%s, 'daily', %s)",
                              (announcement_id, Jsonb(cells(**ANSWER))))
        self.calls = []

    def extract(self, run, announcement_id, body):
        """便宜档第 2 遍在第一份金标上错一格；开思考的那款贵 5 倍、慢 4 倍。"""
        self.calls.append((run["route"], run["thinking"], run["label"]))
        values = dict(ANSWER)
        if run["route"] == "qwen-flash" and run["label"].endswith("#2") and announcement_id == self.gold_ids[0]:
            values["purpose"] = "股权激励"
        thinking = run["thinking"]
        return result(announcement_id, cells(**values), cost="0.005" if thinking else "0.001",
                      total_ms=8000 if thinking else 2000, ttft_ms=5000 if thinking else 500)

    def test_each_candidate_runs_n_times_and_gets_mean_spread_cost_latency(self):
        with patch.object(runner, "_extract", side_effect=self.extract):
            found = selection.run_selection("ref", candidates=["qwen-flash", "qwen-plus", "qwen-plus-thinking"],
                                            runs=3, silver_limit=3, concurrency=2)
            calls = len(self.calls)
            again = selection.run_selection("ref", candidates=["qwen-flash", "qwen-plus", "qwen-plus-thinking"],
                                            runs=3, silver_limit=3, concurrency=2)
        self.assertEqual((found["status"], found["stopped"]), ("finished", None))
        self.assertEqual(calls, 3 * (3 * 4 + 3))
        # 同样参数再点一次：不花钱，还是那一次，只重新算。
        self.assertEqual((again["selection_id"], len(self.calls)), (found["selection_id"], calls))
        with patch.object(runner, "_extract", side_effect=self.extract):
            fresh = selection.run_selection("ref", candidates=["qwen-flash", "qwen-plus", "qwen-plus-thinking"],
                                            runs=3, silver_limit=3, concurrency=2, fresh=True, lesson=None)
        self.assertNotEqual(fresh["selection_id"], found["selection_id"])
        self.assertEqual(len(self.calls), 2 * calls)
        rows = {row["key"]: row for row in found["result"]["rows"]}
        flash = rows["qwen-flash"]
        self.assertEqual(flash["runs_done"], 3)
        self.assertEqual([round(value, 4) for value in flash["gold_f1_runs"]], [1.0, 0.9375, 1.0])
        self.assertAlmostEqual(flash["spread"], 0.0625)
        self.assertAlmostEqual(flash["gold_f1"], (1 + 0.9375 + 1) / 3)
        self.assertEqual((flash["silver_f1"], flash["silver_docs"], flash["fatal"]), (1.0, 3, 0))
        self.assertEqual(rows["qwen-plus"]["spread"], 0)
        thinking = rows["qwen-plus-thinking"]
        self.assertEqual({(route, on) for route, on, _label in self.calls if route == "qwen-plus"},
                         {("qwen-plus", False), ("qwen-plus", True)})  # 同一条路由，两个候选
        self.assertAlmostEqual(thinking["cost_per_doc_usd"], 0.005)
        self.assertEqual((thinking["ttft_ms_p50"], thinking["total_ms_p50"], thinking["fail_rate"]), (5000, 8000, 0))
        self.assertEqual(thinking["cost_known"], 15)
        ranking = [item["key"] for item in found["ranking"]["ranking"]]
        # 缺省权重下效果和稳定性占七成：关思考的又准又稳又便宜排第一；开思考的准而稳但贵且慢；
        # 便宜档有一遍错了一格，效果和稳定性都垫底。
        self.assertEqual(ranking, ["qwen-plus", "qwen-plus-thinking", "qwen-flash"])
        by_cost = selection.read(found["selection_id"], self.conn, weights={"effect": 0, "stability": 0, "cost": 100, "latency": 0})
        self.assertEqual(by_cost["ranking"]["ranking"][-1]["key"], "qwen-plus-thinking")
        text = found["markdown"]
        self.assertIn("| qwen3.7-plus（开思考） | 100.0% | 0.0 个百分点 | 100.0%※ |", text)
        self.assertIn("| qwen3.8-flash | 97.9% | 6.2 个百分点 | 100.0% |", text)
        metrics = {(item["metric"], point["version"]): float(point["value"])
                   for item in effects.read(lesson=6, conn=self.conn) for point in item["history"]}
        self.assertEqual(metrics[("选型：几遍之间 F1 最大差", "ref/qwen-flash")], 6.2)
        self.assertEqual(metrics[("选型：单份费用", "ref/qwen-plus-thinking")], 0.005)
        self.assertEqual(metrics[("选型：首字延迟中位数", "ref/qwen-plus")], 500)
        self.assertEqual(metrics[("选型：金标 F1", "ref/qwen-plus")], 100)

    def test_interrupted_selection_resumes_without_paying_twice(self):
        from backend.common import llm

        def flaky(run, announcement_id, body):
            if run["label"] == "qwen-plus#2":
                raise llm.LLMRateLimited(reason="ExceededBudget: budget has been exceeded")
            return self.extract(run, announcement_id, body)

        with patch.object(runner, "_extract", side_effect=flaky):
            first = selection.run_selection("ref", candidates=["qwen-plus"], runs=2, silver_limit=0, lesson=None)
        self.assertEqual(first["status"], "stopped")
        self.assertIn("预算", first["stopped"])
        self.assertEqual(first["result"]["rows"][0]["runs_done"], 2)  # 第 2 遍建了但一份没成
        paid = len(self.calls)
        with patch.object(runner, "_extract", side_effect=self.extract):
            second = selection.run_selection("ref", candidates=["qwen-plus"], runs=2, silver_limit=0, lesson=None)
        self.assertEqual(second["selection_id"], first["selection_id"])
        self.assertEqual(second["status"], "finished")
        self.assertEqual(len(self.calls) - paid, 4)  # 只补第 2 遍的 4 份
        with self.assertRaises(ValueError):
            selection.run_selection("ref", candidates=["没有这个候选"])
