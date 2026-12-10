"""第 3 课的关键功能：分层抽金标、埋错例和核定、银标生成和抽检、留出只看一次、一键测基线。

要数据库。模型调用全部用替身，公告是虚构公司的。
"""

import json
from datetime import date
from unittest.mock import patch

import backend.evals as evals
from backend.common import effects
from backend.evals import cards, gold, runner, samples, scoring, silver, strata
from tests.evals_support import DatabaseCase, cells, result

BEFORE = date(2002, 1, 1)
TITLES = {
    "plan": "关于回购公司股份方案的公告", "report": "回购股份报告书",
    "progress": "关于回购公司股份的进展公告", "completion": "关于股份回购实施结果暨股份变动的公告",
    "termination": "关于终止回购公司股份的公告", "correction": "关于回购股份方案的更正公告",
    "restricted": "关于回购注销部分限制性股票的公告", "other": "关于回购股份事项前十大股东持股情况的公告",
}
ANSWER = {"stage": "进展", "purpose": "注销", "amount_lower": "3,000万元", "amount_upper": "6,000万元",
          "price_cap": "10元/股"}


class Lesson03Tests(DatabaseCase):
    def setUp(self):
        super().setUp()
        self.clean_evals()
        counts = {"plan": 6, "report": 4, "progress": 30, "completion": 5, "termination": 1,
                  "correction": 3, "restricted": 3, "other": 4}
        self.by_layer = {layer: self.announcements(count, TITLES[layer]) for layer, count in counts.items()}
        self.as_app()
        self.calls = []
        patcher = patch.object(runner, "_detail", return_value={})
        patcher.start()
        self.addCleanup(patcher.stop)

    def fake_extract(self, by_route=None):
        """按路由给不同的抽取结果；缺省所有路由都抽出 ANSWER。"""
        def extract(run, announcement_id, body):
            self.calls.append((run["route"], announcement_id))
            make = (by_route or {}).get(run["route"])
            return make(announcement_id) if make else result(announcement_id, cells(**ANSWER))
        return patch.object(runner, "_extract", side_effect=extract)

    def prepare_gold(self):
        samples.draw_gold(seed=1, before=BEFORE, conn=self.conn)
        with self.fake_extract():
            gold.prefill()

    def review_all(self, *, miss=0):
        """模拟学员：埋了错的格改回原值（故意漏掉 miss 个），其余确认。"""
        traps = {(row["announcement_id"], row["field"]): row["truth"] for row in self.conn.execute(
            "SELECT announcement_id, field, truth FROM eval_gold_traps ORDER BY id")}
        skipped = set(list(traps)[:miss])
        with patch.object(gold.extraction, "announcement_pages", return_value=["任意一页"]):
            for item in gold.summary(self.conn)["docs"]:
                for name in ANSWER.keys() | {"first_plan_date", "funding_source", "repurchased_amount"}:
                    key = (item["announcement_id"], name)
                    truth = traps.get(key)
                    if key in traps and key not in skipped:
                        gold.review(*key, "correct", value=truth and truth["value"],
                                    page=truth and truth["page"], quote=truth and truth["quote"],
                                    note="对照原件改回", conn=self.conn)
                    else:
                        gold.review(*key, "confirm", conn=self.conn)
        return len(traps), len(skipped)

    def test_gold_is_stratified_reproducible_and_marked(self):
        first = samples.draw_gold(seed=1, before=BEFORE, conn=self.conn)
        self.assertTrue(first["created"])
        self.assertEqual(first["shortfall"], {"termination": 1})  # 这一层只有 1 份原件，配额是 2
        picked = {}
        for item in first["items"]:
            self.assertEqual(strata.stratum(item["title"]), item["stratum"])
            picked[item["stratum"]] = picked.get(item["stratum"], 0) + 1
        self.assertEqual(picked, {**strata.GOLD_QUOTA, "termination": 1})
        again = samples.draw_gold(seed=999, before=BEFORE, conn=self.conn)
        self.assertFalse(again["created"])
        self.assertEqual([i["announcement_id"] for i in again["items"]],
                         [i["announcement_id"] for i in first["items"]])
        ids = evals.gold_ids(self.conn)
        self.assertEqual(len(ids), 19)
        self.assertTrue(evals.is_gold(ids[0], self.conn))
        self.assertFalse(evals.is_gold(self.by_layer["other"][0], self.conn))
        pool = samples.draw_pool(size=500, seed=1, before=BEFORE, conn=self.conn)
        members = set(runner.resolve_sample(samples.POOL, self.conn))
        self.assertEqual(pool["size"], len(members))
        self.assertFalse(members & set(ids))
        self.assertFalse(members & set(self.by_layer["other"]))
        self.assertEqual(len(members), 52 - 19)

    def test_coverage_counts_every_layer(self):
        found = samples.coverage(before=BEFORE, conn=self.conn)
        mine = {item["stratum"]: item["eligible"] for item in found["items"]}
        self.assertEqual(mine, {"plan": 6, "report": 4, "progress": 30, "completion": 5, "termination": 1,
                                "correction": 3, "restricted": 3, "other": 4})
        self.assertGreater(found["named_share"], 0)

    def test_traps_stay_hidden_until_every_cell_is_reviewed(self):
        self.prepare_gold()
        planted = gold.plant_traps(seed=3, count=5, conn=self.conn)
        self.assertTrue(planted["created"])
        self.assertGreaterEqual(planted["planted"], 5)
        self.assertEqual(gold.plant_traps(seed=4, count=9, conn=self.conn),
                         {"planted": planted["planted"], "created": False})
        kinds = {row["trap_type"] for row in self.conn.execute("SELECT trap_type FROM eval_gold_traps")}
        self.assertGreaterEqual(len(kinds), 4)
        before = gold.summary(self.conn)
        self.assertIsNone(before["traps"])
        first = before["docs"][0]["announcement_id"]
        shown = json.dumps(gold.doc(first, self.conn), default=str, ensure_ascii=False)
        self.assertNotIn("trap", shown)
        with self.assertRaises(gold.GoldError):
            gold.finish(self.conn)
        total, missed = self.review_all(miss=1)
        done = gold.finish(self.conn)
        self.assertTrue(done["complete"])
        self.assertEqual((done["traps"]["planted"], done["traps"]["found"]), (total, total - missed))
        self.assertEqual(done["corrected_cells"], total - missed)
        metrics = {item["metric"]: item["latest"]["value"] for item in effects.read(lesson=3, conn=self.conn)}
        self.assertEqual(metrics["埋的错例找出个数"], total - missed)
        # 改正过的格，答案是改后的值；漏掉的那格，答案还是埋进去的错值。
        answers = gold.answers(self.conn)
        self.assertEqual(len(answers), 19)
        for item in done["traps"]["items"]:
            answer = answers[item["announcement_id"]][item["field"]]
            expected = item["truth"] if item["found"] else item["planted"]
            self.assertEqual(answer and answer["value"], expected and expected["value"])

    def test_review_checks_the_value_and_is_append_only(self):
        self.prepare_gold()
        target = gold.summary(self.conn)["docs"][0]["announcement_id"]
        pages = ["第一页\n回购资金总额不超过人民币 8,000 万元（含）", "第二页"]
        with patch.object(gold.extraction, "announcement_pages", return_value=pages):
            with self.assertRaises(gold.GoldError) as raised:
                gold.review(target, "amount_upper", "correct", value="8,000万", page=1, quote="x", conn=self.conn)
            self.assertEqual(raised.exception.status_code, 422)
            with self.assertRaises(gold.GoldError):
                gold.review(target, "amount_upper", "correct", value="8,000万元", conn=self.conn)
            good = gold.review(target, "amount_upper", "correct", value="8,000 万元", page=1,
                               quote="不超过人民币 8,000 万元", note="原文第 1 页", conn=self.conn)
            self.assertTrue(good["quote_found"])
            off = gold.review(target, "amount_upper", "correct", value="8,000 万元", page=2,
                              quote="不超过人民币 8,000 万元", conn=self.conn)
            self.assertFalse(off["quote_found"])
            empty = gold.review(target, "amount_lower", "correct", value=None, conn=self.conn)
            self.assertIsNone(empty["value"])
            self.assertEqual(gold.locate(target, "8,000万元"),
                             [{"page": 1, "quote": "回购资金总额不超过人民币 8,000 万元（含）"}])
        answer = {row["field"]: row for row in self.conn.execute(
            "SELECT * FROM eval_gold_answers WHERE announcement_id = %s", (target,))}
        self.assertEqual(answer["amount_upper"]["cell"]["page"], 2)  # 最新一次核定算数
        self.assertEqual(answer["amount_lower"]["cell"], None)
        history = self.conn.execute("SELECT count(*) AS n FROM eval_gold_reviews WHERE announcement_id = %s",
                                    (target,)).fetchone()["n"]
        self.assertEqual(history, 3)
        self.conn.execute("SAVEPOINT s")
        with self.assertRaises(self.psycopg.errors.InsufficientPrivilege):
            self.conn.execute("UPDATE eval_gold_reviews SET action = 'confirm'")
        self.conn.execute("ROLLBACK TO SAVEPOINT s")
        with self.assertRaises(gold.GoldError):  # 已经开始核了，不能再埋
            gold.plant_traps(conn=self.conn)

    def test_analyst_cannot_read_answers_or_traps(self):
        self.prepare_gold()
        self.conn.execute("RESET ROLE")
        self.conn.execute("SET LOCAL ROLE ro_analyst")
        for table in ("eval_gold_traps", "eval_gold_prefill", "eval_gold_answers", "eval_silver",
                      "eval_gold_reviews"):
            self.conn.execute("SAVEPOINT s")
            with self.assertRaises(self.psycopg.errors.InsufficientPrivilege, msg=table):
                self.conn.execute(f"SELECT * FROM {table}")
            self.conn.execute("ROLLBACK TO SAVEPOINT s")
        self.assertEqual(self.conn.execute("SELECT count(*) AS n FROM eval_runs").fetchone()["n"], 1)
        some = self.conn.execute("SELECT eval_is_gold(%s) AS gold", (self.by_layer["other"][0],)).fetchone()
        self.assertFalse(some["gold"])

    def silver_routes(self):
        """主力全抽成 ANSWER；第二家对编号尾数为偶数的抽得一样，奇数的用途不同。"""
        def second(announcement_id):
            same = int(announcement_id[-1]) % 2 == 0
            return result(announcement_id, cells(**{**ANSWER, "purpose": "注销" if same else "股权激励"}))
        return {"buyback-deepseek": second}

    def test_silver_needs_both_models_to_agree_and_stops_at_target(self):
        samples.draw_gold(seed=1, before=BEFORE, conn=self.conn)
        samples.draw_pool(size=500, seed=1, before=BEFORE, conn=self.conn)
        with self.fake_extract(self.silver_routes()):
            stats = silver.generate(target=6, seed=1, concurrency=2)
        self.assertGreaterEqual(stats["agreed_count"], 6)
        self.assertEqual(stats["silver_total"], stats["agreed_count"])
        self.assertEqual(stats["daily"] + stats["holdout"], stats["silver_total"])
        self.assertAlmostEqual(stats["pass_rate"], stats["agreed_count"] / stats["sent"])
        differs = {item["field"]: item["count"] for item in stats["differs"]}
        self.assertEqual(differs["purpose"], stats["both_verified"] - stats["agreed_count"])
        rows = self.conn.execute("SELECT announcement_id FROM eval_silver").fetchall()
        self.assertTrue(all(int(row["announcement_id"][-1]) % 2 == 0 for row in rows))
        gold_ids = set(evals.gold_ids(self.conn))
        self.assertFalse(gold_ids & {row["announcement_id"] for row in rows})
        metrics = {item["metric"]: item["latest"]["value"] for item in effects.read(lesson=3, conn=self.conn)}
        self.assertEqual(metrics["银标份数"], stats["silver_total"])
        # 再调一次：已经够了，不再花钱。
        before = len(self.calls)
        with self.fake_extract(self.silver_routes()):
            silver.generate(target=6, seed=1)
        self.assertEqual(len(self.calls), before)

    def test_main_failures_are_not_sent_to_the_second_model(self):
        samples.draw_pool(size=10, seed=1, before=BEFORE, conn=self.conn)
        routes = {"buyback": lambda i: result(i, cells(**ANSWER), verified=int(i[-1]) % 2 == 0)}
        with self.fake_extract(routes):
            stats = silver.generate(target=50, seed=1, max_candidates=10)
        sent_second = [i for route, i in self.calls if route == "buyback-deepseek"]
        self.assertTrue(sent_second)
        self.assertTrue(all(int(i[-1]) % 2 == 0 for i in sent_second))
        self.assertEqual((stats["sent"], stats["second_sent"]), (10, stats["main_verified"]))

    def test_spot_check_gives_the_silver_error_rate(self):
        samples.draw_pool(size=500, seed=1, before=BEFORE, conn=self.conn)
        with self.fake_extract(), patch.object(silver, "in_holdout", return_value=False):
            silver.generate(target=6, seed=1)
        batch = silver.new_spot_batch(size=4, seed=5, conn=self.conn)
        self.assertEqual((batch["total"], batch["done"], batch["error_rate"]), (4, 0, None))
        self.assertEqual(silver.new_spot_batch(size=4, seed=5, conn=self.conn)["docs"], batch["docs"])
        with self.assertRaises(silver.SilverError):
            silver.spot_finish(batch["batch_id"], self.conn)
        for index, item in enumerate(batch["docs"]):
            shown = silver.spot_doc(batch["batch_id"], item["announcement_id"], self.conn)
            verdicts = [{"field": c["field"], "verdict": "wrong" if index == 0 and c["field"] == "purpose" else "right"}
                        for c in shown["cells"]]
            state = silver.spot_judge(batch["batch_id"], item["announcement_id"], verdicts, conn=self.conn)
        self.assertEqual((state["complete"], state["wrong_docs"], state["error_rate"]), (True, 1, 0.25))
        silver.spot_finish(batch["batch_id"], self.conn)
        metrics = {item["metric"]: item["latest"]["value"] for item in effects.read(lesson=3, conn=self.conn)}
        self.assertEqual(metrics["银标错误率"], 25)

    def test_holdout_can_be_looked_at_only_once(self):
        samples.draw_pool(size=500, seed=1, before=BEFORE, conn=self.conn)
        with self.fake_extract(), patch.object(silver, "in_holdout", side_effect=lambda i, seed: int(i[-1]) < 5):
            silver.generate(target=8, seed=1)
            first = silver.reveal_holdout("ref", route="qwen-flash")
            calls = len(self.calls)
            second = silver.reveal_holdout("ref", route="qwen-flash")
        self.assertFalse(first["already"])
        self.assertEqual(first["scores"]["overall"]["f1"], 1.0)
        self.assertTrue(second["already"])
        self.assertEqual(second["created_at"], first["created_at"])
        self.assertEqual(len(self.calls), calls)
        self.assertEqual(len(silver.holdout_views(self.conn)), 1)

    def test_baseline_scores_gold_and_silver_and_records_the_numbers(self):
        self.prepare_gold()
        gold.plant_traps(seed=3, count=4, conn=self.conn)
        self.review_all()
        samples.draw_pool(size=500, seed=1, before=BEFORE, conn=self.conn)
        with self.fake_extract(), patch.object(silver, "in_holdout", return_value=False):
            silver.generate(target=5, seed=1)
        # 被测的这一版把金额上限抄成了别的数：每份 5 个有值格里错 1 个。
        wrong = {"qwen-flash": lambda i: result(i, cells(**{**ANSWER, "amount_upper": "7,000万元"}),
                                                cost="0.002", total_ms=4000, ttft_ms=800)}
        with self.fake_extract(wrong):
            card = cards.baseline("ref", route="qwen-flash", lesson=3)
            calls = len(self.calls)
            again = cards.baseline("ref", route="qwen-flash", lesson=3)
            self.assertEqual(len(self.calls), calls)  # 同一版再测，不重跑
            fresh = cards.baseline("ref", route="qwen-flash", lesson=3, fresh=True)
            self.assertGreater(len(self.calls), calls)
        self.assertEqual(card["gold"]["docs"], 19)
        self.assertAlmostEqual(card["gold"]["overall"]["f1"], 0.8)
        self.assertAlmostEqual(card["silver"]["overall"]["f1"], 0.8)
        self.assertAlmostEqual(card["gap"], 0.0)
        self.assertEqual(card["gold"]["fields"]["amount_upper"]["tp"], 0)
        self.assertEqual(card["gold"]["kinds"], {"value_wrong": 19})
        self.assertEqual(card["levels"]["serious"], 19 + card["silver"]["docs"])
        self.assertAlmostEqual(card["timing"]["cost_per_doc_usd"], 0.002)
        self.assertEqual((card["timing"]["ttft_ms_p50"], card["timing"]["total_ms_p50"]), (800, 4000))
        self.assertAlmostEqual(card["yearly_cost_usd"], 0.002 * scoring.yearly_volume(self.conn))
        self.assertEqual(again["gold_run_id"], card["gold_run_id"])
        self.assertNotEqual(fresh["gold_run_id"], card["gold_run_id"])
        metrics = {item["metric"]: item["latest"] for item in effects.read(lesson=3, conn=self.conn)}
        self.assertEqual(metrics["金标 F1"]["value"], 80)
        self.assertEqual(metrics["金标 F1"]["version"], "ref/qwen-flash")
        for name in ("银标 F1", "单份费用", "首字延迟中位数", "首字延迟 95 分位", "总耗时中位数",
                     "致命错误条数", "全年费用估算", "金标银标 F1 差"):
            self.assertIn(name, metrics)
        self.assertEqual([c["id"] for c in cards.latest("ref", route="qwen-flash", count=5, conn=self.conn)],
                         [fresh["id"], again["id"]])
