"""评测接口：参数把关、回放时看不到的公告、耗时操作起后台任务。要数据库，模型用替身。"""

from datetime import date
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend import main
from backend.evals import api, gold, runner, samples
from tests.evals_support import DatabaseCase, cells, result

BEFORE = date(2002, 1, 1)
ANSWER = {"stage": "进展", "amount_upper": "6,000万元"}


class EvalsApiTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        self.clean_evals()
        self.ids = self.announcements(3)
        self.as_app()
        samples.draw_gold(seed=1, before=BEFORE, quota={"progress": 2}, conn=self.conn)
        self.gold_ids = [item["announcement_id"] for item in samples.set_items(samples.GOLD, self.conn)]
        with patch.object(runner, "_detail", return_value={}), \
                patch.object(runner, "_extract", side_effect=lambda run, i, body: result(i, cells(**ANSWER))):
            gold.prefill()
        gold.plant_traps(seed=1, count=2, conn=self.conn)
        self.client = TestClient(main.app)
        self.started = []
        patcher = patch.object(api.jobs, "start", side_effect=lambda kind, params, target: self.started.append(
            (kind, params, target)) or 7)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_options_list_versions_routes_and_candidates(self):
        body = self.client.get("/evals/options").json()
        self.assertIn("ref", [item["version"] for item in body["prompt_versions"]])
        self.assertIn("buyback", [item["route"] for item in body["routes"]])
        thinking = {item["key"]: item["thinking"] for item in body["candidates"]}
        self.assertEqual((thinking["qwen-plus"], thinking["qwen-plus-thinking"]), (False, True))
        self.assertEqual(set(body["explain"]), {"precision", "recall", "f1"})

    def test_gold_pages_never_show_where_the_traps_are(self):
        summary = self.client.get("/evals/gold").json()
        self.assertTrue(summary["traps_ready"])
        self.assertIsNone(summary["traps"])
        for announcement_id in self.gold_ids:
            text = self.client.get(f"/evals/gold/{announcement_id}").text
            self.assertNotIn("trap", text)
            self.assertNotIn("truth", text)
        self.assertEqual(self.client.post("/evals/gold/finish").status_code, 409)
        self.assertNotIn("traps", self.client.get("/evals/overview").json()["gold"].get("docs", {}))

    def test_replay_hides_announcements_published_later(self):
        target = self.gold_ids[0]
        self.assertEqual(self.client.get(f"/evals/gold/{target}").status_code, 200)
        early = {"X-Workbench-As-Of": "2001-01-02"}  # 这份公告 2001-06-04 才挂网
        for path in (f"/evals/gold/{target}", f"/evals/gold/{target}/locate?q=6,000"):
            response = self.client.get(path, headers=early)
            self.assertEqual((response.status_code, response.json()["detail"]), (404, "找不到这份公告"))
        later = {"X-Workbench-As-Of": "2001-06-06"}
        self.assertEqual(self.client.get(f"/evals/gold/{target}", headers=later).status_code, 200)

    def test_review_rejects_values_that_cannot_be_scored(self):
        target = self.gold_ids[0]
        with patch.object(gold.extraction, "announcement_pages", return_value=["回购不超过 8,000 万元"]):
            bad = self.client.post(f"/evals/gold/{target}/review", json={
                "field": "amount_upper", "action": "correct", "value": "八千万", "page": 1, "quote": "回购"})
            self.assertEqual(bad.status_code, 422)
            self.assertIn("带单位", bad.json()["detail"])
            good = self.client.post(f"/evals/gold/{target}/review", json={
                "field": "amount_upper", "action": "correct", "value": "8,000 万元", "page": 1,
                "quote": "回购不超过 8,000 万元", "note": "原文第 1 页"}, headers={"X-Workbench-Role": "compliance"})
        self.assertEqual((good.status_code, good.json()["quote_found"]), (201, True))
        saved = self.conn.execute("SELECT role_code, note FROM eval_gold_reviews ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual((saved["role_code"], saved["note"]), ("compliance", "原文第 1 页"))
        missing = self.client.post("/evals/gold/不存在/review", json={"field": "stage", "action": "confirm"})
        self.assertEqual(missing.status_code, 404)

    def test_long_runs_start_a_job_after_checking_the_target(self):
        unknown_route = self.client.post("/evals/baseline", json={"prompt_version": "ref", "route": "别家的路由"})
        self.assertEqual(unknown_route.status_code, 422)
        unknown_version = self.client.post("/evals/baseline", json={"prompt_version": "v99"})
        self.assertEqual(unknown_version.status_code, 404)
        self.assertEqual(self.started, [])
        response = self.client.post("/evals/baseline", json={"prompt_version": "ref", "route": "qwen-flash"})
        self.assertEqual((response.status_code, response.json()["job_id"]), (202, 7))
        self.assertEqual(response.json()["counts"], {"gold": 2, "silver": 0})
        self.assertEqual(self.started[0][0], "baseline")
        for path, body, kind in (
                ("/evals/checks", {"prompt_version": "ref", "size": 3}, "checks"),
                ("/evals/compare", {"base": "ref", "new": "ref"}, "compare"),
                ("/evals/selection", {"prompt_version": "ref", "candidates": ["qwen-flash"]}, "selection"),
                ("/evals/holdout/reveal", {"prompt_version": "ref"}, "holdout")):
            response = self.client.post(path, json=body)
            self.assertEqual(response.status_code, 202, path)
            self.assertEqual(self.started[-1][0], kind)
        bad = self.client.post("/evals/selection", json={"prompt_version": "ref", "candidates": ["不认识"]})
        self.assertEqual(bad.status_code, 422)

    def test_levels_and_read_only_pages_answer_before_anything_has_run(self):
        saved = self.client.post("/evals/levels", json={"items": [{"key": "page_wrong", "level": "ignore"}]})
        self.assertEqual((saved.status_code, saved.json()["version"]), (201, 1))
        self.assertEqual(self.client.post("/evals/levels", json={"items": [{"key": "x", "level": "fatal"}]}).status_code, 422)
        self.assertIsNone(self.client.get("/evals/checks").json()["batch"])
        self.assertIsNone(self.client.get("/evals/reconcile").json()["batch"])
        self.assertIsNone(self.client.get("/evals/selection").json()["selection"])
        self.assertIsNone(self.client.get("/evals/errors").json()["card"])
        self.assertEqual(self.client.get("/evals/compare?base=ref&new=ref").json()["missing"], ["ref/buyback"] * 2)
        self.assertEqual(self.client.get("/evals/silver").json()["stats"]["silver_total"], 0)
        self.assertEqual(self.client.get("/evals/jobs/123456789").status_code, 404)
