"""批量运行器：并发上限、单份失败不拖累整批、429 退避、预算用尽停下、断点续跑、跑前估算。"""

import threading
import time
from contextlib import redirect_stdout
from io import StringIO
from unittest import TestCase
from unittest.mock import patch

from backend.common import llm
from backend.evals import cli, runner
from backend.extraction import ExtractionUnavailable
from tests.evals_support import DatabaseCase, cells, result

RUN = {"prompt_version": "ref", "route": "buyback", "thinking": False, "dict_version": "",
       "variant": "", "params": {}}


def quiet_gate():
    return runner._Gate(sleep=lambda seconds: None, base=0.0)


class ProcessOneTests(TestCase):
    def setUp(self):
        patcher = patch.object(runner, "_detail", return_value={})
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_one(self, side_effect):
        with patch.object(runner, "_extract", side_effect=side_effect) as extract:
            row = runner.process_one(RUN, "demo-1", quiet_gate())
        return row, extract.call_count

    def test_success_keeps_tokens_cost_and_latency(self):
        row, calls = self.run_one([result("demo-1", cells(stage="进展"))])
        self.assertEqual((row["status"], calls, row["ttft_ms"], row["total_ms"]), ("ok", 1, 200, 1000))
        self.assertEqual(str(row["cost_usd"]), "0.001")

    def test_rate_limit_backs_off_then_succeeds(self):
        gate = quiet_gate()
        effects = [llm.LLMRateLimited(reason="HTTP 429：rate limit"), llm.LLMRateLimited(reason="HTTP 429"),
                   result("demo-1", cells(stage="进展"))]
        with patch.object(runner, "_extract", side_effect=effects):
            row = runner.process_one(RUN, "demo-1", gate)
        self.assertEqual((row["status"], row["attempts"], gate.hits), ("ok", 3, 2))

    def test_budget_exhausted_stops_the_batch_instead_of_retrying(self):
        with patch.object(runner, "_extract",
                          side_effect=llm.LLMRateLimited(reason="HTTP 400：Budget has been exceeded")), \
                self.assertRaises(runner.BudgetExhausted):
            runner.process_one(RUN, "demo-1", quiet_gate())

    def test_gateway_error_retries_then_fails_only_this_document(self):
        row, calls = self.run_one(llm.LLMGatewayError(reason="HTTP 500"))
        self.assertEqual((row["status"], calls), ("failed", 3))
        self.assertIn("HTTP 500", row["error"])

    def test_missing_original_is_unavailable_not_failed(self):
        row, calls = self.run_one(ExtractionUnavailable(409, "此公告尚未归档原件"))
        self.assertEqual((row["status"], row["error"], calls), ("unavailable", "此公告尚未归档原件", 1))

    def test_unexpected_error_is_contained(self):
        row, _ = self.run_one(RuntimeError("怪事"))
        self.assertEqual(row["status"], "failed")

    def test_gate_makes_everyone_wait(self):
        slept = []
        gate = runner._Gate(sleep=slept.append, base=4.0)
        gate.limited(1)
        self.assertGreater(gate.resume_at, time.monotonic() + 2)
        gate.resume_at = time.monotonic() + 0.01
        gate.sleep = time.sleep
        gate.wait()
        self.assertLessEqual(gate.resume_at, time.monotonic())


class RunnerDatabaseTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        self.ids = self.announcements(8)
        self.as_app()
        patcher = patch.object(runner, "_detail", return_value={})
        patcher.start()
        self.addCleanup(patcher.stop)

    def spec(self, **changes):
        return runner.RunSpec(**{"sample_set": "test", "prompt_version": "ref", "route": "buyback",
                                 "ids": self.ids, "concurrency": 3, **changes})

    def test_batch_respects_concurrency_and_one_failure_does_not_stop_it(self):
        active, peak, lock = [0], [0], threading.Lock()

        def extract(run, announcement_id, body):
            with lock:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            time.sleep(0.02)
            with lock:
                active[0] -= 1
            if announcement_id == self.ids[2]:
                raise llm.LLMBadResponse("模型没有按要求输出 JSON")
            return result(announcement_id, cells(stage="进展"), verified=announcement_id != self.ids[3])

        with patch.object(runner, "_extract", side_effect=extract), \
                patch.object(runner._Gate, "sleep", lambda self, seconds: None, create=True):
            summary = runner.run(self.spec(), gate=quiet_gate())
        self.assertLessEqual(peak[0], 3)
        self.assertGreaterEqual(peak[0], 2)
        self.assertEqual((summary["status"], summary["ok"], summary["failed"]), ("finished", 7, 1))
        self.assertEqual(summary["verified"], 6)
        self.assertAlmostEqual(summary["fail_rate"], 1 / 8)
        self.assertEqual(summary["cost_known"], 7)

    def test_resume_only_reruns_what_is_not_done(self):
        broken = set(self.ids[:3])
        seen = []

        def extract(run, announcement_id, body):
            seen.append(announcement_id)
            if announcement_id in broken:
                raise llm.LLMGatewayError(reason="HTTP 500")
            return result(announcement_id, cells(stage="进展"))

        with patch.object(runner, "_extract", side_effect=extract):
            first = runner.run(self.spec(group_id="g", label="a"), gate=quiet_gate())
            self.assertEqual((first["ok"], first["failed"]), (5, 3))
            broken.clear()
            seen.clear()
            second = runner.run(self.spec(group_id="g", label="a"), gate=quiet_gate())
        self.assertEqual(second["run_id"], first["run_id"])
        self.assertEqual(sorted(seen), sorted(self.ids[:3]))
        self.assertEqual((second["ok"], second["failed"], second["status"]), (8, 0, "finished"))

    def test_budget_exhausted_stops_and_leaves_the_rest_pending(self):
        def extract(run, announcement_id, body):
            raise llm.LLMRateLimited(reason="ExceededBudget: budget has been exceeded")

        with patch.object(runner, "_extract", side_effect=extract):
            summary = runner.run(self.spec(concurrency=2), gate=quiet_gate())
        self.assertEqual(summary["status"], "stopped")
        self.assertIn("预算", summary["stop_reason"])
        self.assertEqual((summary["ok"], summary["pending"]), (0, 8))

    def test_estimate_uses_measured_samples(self):
        self.assertIsNone(runner.estimate(100, route="路由甲"))
        with patch.object(runner, "_extract",
                          side_effect=lambda run, i, body: result(i, cells(stage="进展"), cost="0.002",
                                                                  total_ms=6000)):
            runner.run(self.spec(route="路由甲"), gate=quiet_gate())
        found = runner.estimate(1000, route="路由甲", prompt_version="ref", concurrency=4)
        self.assertAlmostEqual(found["cost_usd"], 2.0)
        self.assertAlmostEqual(found["seconds"], 1500)
        self.assertEqual(found["samples"], 8)

    def test_missing_readings_and_measured_zero_have_different_estimates_and_reports(self):
        route = self.tag
        run_id = runner.create_run(self.spec(route=route))
        self.conn.execute("UPDATE eval_run_items SET status='ok' WHERE run_id=%s", (run_id,))
        self.assertIsNone(runner.estimate(100, route=route))
        summary = runner.summary(run_id)
        self.assertIsNone(summary["cost_total"])
        output = StringIO()
        with redirect_stdout(output):
            cli.print_summary(summary)
        for label in ("输入 未知", "输出 未知", "首字延迟（0 份）中位 未知", "已知费用小计 未知"):
            self.assertIn(label, output.getvalue())

        self.conn.execute("UPDATE eval_run_items SET total_ms=1000 WHERE run_id=%s", (run_id,))
        self.assertIsNone(runner.estimate(100, route=route))
        self.conn.execute("UPDATE eval_run_items SET cost_usd=0, input_tokens=0, ttft_ms=0 "
                          "WHERE run_id=%s AND announcement_id=%s", (run_id, self.ids[0]))
        estimate = runner.estimate(100, route=route)
        self.assertEqual((estimate["cost_usd"], estimate["cost_known"], estimate["time_known"]), (0, 1, 8))
        self.assertEqual((estimate["input_tokens_avg"], estimate["output_tokens_avg"]), (0, None))
        self.assertEqual((estimate["input_known"], estimate["output_known"]), (1, 0))
        output = StringIO()
        with redirect_stdout(output):
            cli.print_estimate(estimate, 100, route)
            cli.print_summary(runner.summary(run_id))
        for label in ("1 份有费用、8 份有耗时", "输入 0 token", "首字延迟（1 份）中位 0 毫秒", "已知费用小计 $0.0000"):
            self.assertIn(label, output.getvalue())

    def test_sample_specs(self):
        self.assertEqual(runner.resolve_sample("ids:a,b", self.conn), ["a", "b"])
        with self.assertRaises(ValueError):
            runner.resolve_sample("no-such-set", self.conn)
