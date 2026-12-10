"""通过 HTTP 入口验证抽取写入及失败边界，网关、提示词库和数据库均用替身。"""

import unittest
from contextlib import ExitStack
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from backend import main
from backend.buyback import FIELDS
from backend.catalog.pdf_volume import VolumeUnavailable
from backend.common import llm
from backend.common.prompts import Prompt, PromptUnavailable
from backend.extraction import service


class ExtractionApiBase(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.client = self.stack.enter_context(TestClient(main.app))
        self.raw = {
            "announcement_id": "demo-1",
            "security_code": "000000.SZ",
            "code_needs_review": False,
            "topic": "share_buyback",
            "available_at": datetime(2025, 3, 4, 15, tzinfo=timezone(timedelta(hours=8))),
        }
        self.model = "示例模型"
        self.stack.enter_context(patch.object(service, "load_announcement", side_effect=lambda _: self.raw))
        write = MagicMock()
        self.insert = write.__enter__.return_value.execute
        self.insert.return_value.fetchone.return_value = {"id": 1}
        self.connect = self.stack.enter_context(patch.object(service.db, "connect", return_value=write))
        self.prompt = self.stack.enter_context(patch.object(
            service.prompts, "get", return_value=Prompt("buyback_extract", "v1", "学习者编写的测试提示词", "db")))
        self.require_volume = self.stack.enter_context(patch.object(service, "require_pdf_volume"))
        self.read_pages = self.stack.enter_context(
            patch.object(service, "read_pages", return_value=["回购不超过1万元。"]))
        self.fields = dict.fromkeys(FIELDS)
        self.fields["amount_upper"] = {"page": 1, "value": "1万元", "quote": "回购不超过1万元。"}
        self.gateway = self.stack.enter_context(patch.object(service.llm, "chat"))
        self.gateway.side_effect = lambda messages, **options: llm.LLMResult(
            text="", route=options["route"], purpose=options["purpose"], trace_id=options["trace_id"],
            data=self.fields, model=self.model, input_tokens=120, output_tokens=30, reasoning_tokens=0,
            cost_usd=Decimal("0.0012"), total_ms=800,
        )


class ExtractionApiTests(ExtractionApiBase):
    def test_validated_result_written_once(self):
        response = self.client.post("/announcements/demo-1/extract")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["inserted"])
        self.assertEqual(response.json()["fields"]["amount_upper"], "10000")
        self.assertIsNone(response.json()["fields"]["amount_lower"])
        self.assertTrue(response.json()["evidence"]["amount_upper"]["verified"])
        self.insert.assert_called_once()
        record = self.insert.call_args.args[1]
        self.assertEqual(record["security_code"], "000000.SZ")
        self.assertEqual((record["prompt_version"], record["model"]), ("v1", "示例模型"))
        self.assertNotIn("available_at", record)
        self.prompt.assert_called_once_with("buyback_extract", "v1")
        options = self.gateway.call_args.kwargs
        self.assertEqual((options["route"], options["purpose"], options["json_mode"]), ("buyback", "extract", True))
        self.assertEqual(options["trace_id"], response.headers["X-Request-ID"])

    def test_response_reports_route_usage_and_trace(self):
        body = self.client.post("/announcements/demo-1/extract").json()
        self.assertEqual((body["prompt_version"], body["route"], body["model"]), ("v1", "buyback", "示例模型"))
        self.assertEqual(body["usage"], {"input_tokens": 120, "output_tokens": 30, "reasoning_tokens": 0,
                                         "cost_usd": "0.0012", "ttft_ms": None, "total_ms": 800})
        self.assertEqual((body["verified"], body["raw_verified"], body["problems"]), (True, True, {}))

    def test_version_route_and_save_are_selectable(self):
        self.prompt.return_value = Prompt("buyback_extract", "ref", "参考版", "file")
        response = self.client.post(
            "/announcements/demo-1/extract?prompt_version=ref&route=buyback-deepseek&save=false")
        self.assertEqual(response.status_code, 200)
        self.assertEqual((response.json()["prompt_version"], response.json()["route"]), ("ref", "buyback-deepseek"))
        self.assertFalse(response.json()["inserted"])
        self.prompt.assert_called_once_with("buyback_extract", "ref")
        self.assertEqual(self.gateway.call_args.kwargs["route"], "buyback-deepseek")
        self.connect.assert_not_called()

    def test_unverified_code_stops_before_gateway(self):
        self.raw.update(security_code="910001", code_needs_review=True)
        response = self.client.post("/announcements/demo-1/extract")
        self.assertEqual(response.status_code, 409)
        self.assertIn("代码待核实", response.json()["detail"])
        self.gateway.assert_not_called()

    def test_placeholder_stops_before_gateway(self):
        self.prompt.side_effect = PromptUnavailable(409, "请先完成第 2 课的回购抽取提示词")
        response = self.client.post("/announcements/demo-1/extract")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["detail"], "请先完成第 2 课的回购抽取提示词")
        self.gateway.assert_not_called()
        self.connect.assert_not_called()

    def test_missing_volume_returns_503_before_prompt_or_gateway(self):
        self.require_volume.side_effect = VolumeUnavailable()
        response = self.client.post("/announcements/demo-1/extract")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["detail"], "请插上 Lexar 外置盘")
        self.prompt.assert_not_called()
        self.gateway.assert_not_called()

    def test_bad_evidence_stops_before_insert(self):
        self.fields["amount_upper"]["quote"] = "回购不超过9万元。"
        response = self.client.post("/announcements/demo-1/extract")
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["detail"], "amount_upper 的原句未在指定页找到")
        self.connect.assert_not_called()

    def test_report_returns_failed_fields_instead_of_422(self):
        self.fields["amount_upper"]["quote"] = "回购不超过9万元。"
        self.fields["stage"] = {"page": 1, "value": "回购", "quote": "回购不超过1万元。"}
        response = self.client.post("/announcements/demo-1/extract?report=true")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertFalse(body["verified"])
        self.assertFalse(body["inserted"])
        self.assertEqual(body["problems"], {"amount_upper": "amount_upper 的原句未在指定页找到"})
        self.assertEqual(body["evidence"]["amount_upper"]["reason"], "amount_upper 的原句未在指定页找到")
        self.assertFalse(body["evidence"]["amount_upper"]["verified"])
        self.assertTrue(body["evidence"]["stage"]["verified"])
        self.assertEqual(body["fields"]["stage"], "回购")
        self.assertIsNone(body["fields"]["amount_upper"])
        self.connect.assert_not_called()

    def test_whitespace_only_slips_are_aligned_and_can_be_switched_off(self):
        self.fields["amount_upper"] = {"page": 1, "value": "1 万元", "quote": "回购不超过 1万元"}
        body = self.client.post("/announcements/demo-1/extract").json()
        self.assertEqual((body["verified"], body["raw_verified"], body["aligned"]), (True, False, ["amount_upper"]))
        self.assertEqual(body["evidence"]["amount_upper"], {
            "page": 1, "value": "1万元", "quote": "回购不超过1万元", "verified": True, "aligned": True,
            "quote_start": 0, "quote_end": 8, "value_start": 5, "value_end": 8})
        self.assertEqual(self.client.post("/announcements/demo-1/extract?align=false").status_code, 422)

    def test_gateway_errors_keep_their_status(self):
        for error, status in ((llm.LLMRateLimited(), 429), (llm.LLMTimeout(), 504),
                              (llm.LLMBadResponse(), 502), (llm.LLMNotConfigured(), 503)):
            with self.subTest(status=status):
                self.gateway.side_effect = error
                self.assertEqual(self.client.post("/announcements/demo-1/extract").status_code, status)
        self.connect.assert_not_called()

    def test_service_returns_failed_result_without_raising(self):
        self.fields["amount_lower"] = {"page": 1, "value": "1万元", "quote": "回购不超过1万元。"}
        self.fields["amount_upper"] = {"page": 2, "value": "1万元", "quote": "回购不超过1万元。"}
        result = service.extract_announcement("demo-1", prompt_version="v1", save=True)
        self.assertFalse(result.verified)
        self.assertEqual(list(result.problems), ["amount_upper"])
        self.assertEqual(result.values["amount_lower"], Decimal(10000))
        self.assertFalse(result.inserted)
        self.connect.assert_not_called()

    def test_model_sees_pages_split_into_lines(self):
        import json

        prompt, user = service.build_messages("提示词", ["第一行\n\n第二行", "次页"])
        self.assertEqual(prompt, {"role": "system", "content": "提示词"})
        source = json.loads(user["content"])
        self.assertEqual(source["原件"], [{"page": 1, "lines": ["第一行", "第二行"]},
                                         {"page": 2, "lines": ["次页"]}])
        self.assertEqual(source["输出字段"], list(FIELDS))
        self.assertIn("JSON", source["输出要求"])


class ReviewRegressionTests(ExtractionApiBase):
    """审查第 2、4、5、8 条在抽取接口上的回归。"""

    def test_replay_cannot_extract_an_announcement_that_is_not_visible_yet(self):
        early = {"X-Workbench-As-Of": "2025-03-03"}
        response = self.client.post("/announcements/demo-1/extract", headers=early)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["detail"], "找不到这份公告，或回放时点还看不到它")
        # 不可见就什么都不做：不读提示词、不读原件、不调模型、不写库。
        for untouched in (self.prompt, self.read_pages, self.gateway, self.connect, self.require_volume):
            untouched.assert_not_called()
        for headers in ({"X-Workbench-As-Of": "2025-03-04"}, {"X-Workbench-As-Of": "2025-03-04T15:00:00+08:00"}, {}):
            with self.subTest(headers=headers):
                self.assertEqual(self.client.post("/announcements/demo-1/extract", headers=headers).status_code, 200)
        self.assertEqual(self.client.post(
            "/announcements/demo-1/extract", headers={"X-Workbench-As-Of": "2025-03-04T14:59:59+08:00"}).status_code, 404)

    def test_service_as_of_is_optional_and_off_by_default(self):
        visible = self.raw["available_at"]
        with self.assertRaises(service.ExtractionUnavailable) as caught:
            service.extract_announcement("demo-1", as_of=visible - timedelta(seconds=1), save=False)
        self.assertEqual(caught.exception.status_code, 404)
        self.gateway.assert_not_called()
        self.assertTrue(service.extract_announcement("demo-1", as_of=visible, save=False).verified)
        self.assertTrue(service.extract_announcement("demo-1", save=False).verified)

    def test_default_422_carries_every_field_reason(self):
        self.fields["amount_upper"]["quote"] = "回购不超过9万元。"
        self.fields["stage"] = {"page": 3, "value": "进展", "quote": "进展公告"}
        response = self.client.post("/announcements/demo-1/extract")
        self.assertEqual(response.status_code, 422)
        body = response.json()
        self.assertEqual(body["detail"], "stage 的原句未在指定页找到")
        self.assertEqual(body["problems"], {"stage": "stage 的原句未在指定页找到",
                                            "amount_upper": "amount_upper 的原句未在指定页找到"})
        self.assertFalse(body["verified"])
        self.assertEqual(body["evidence"]["amount_upper"]["reason"], "amount_upper 的原句未在指定页找到")
        self.assertEqual(body["usage"]["cost_usd"], "0.0012")
        self.connect.assert_not_called()

    def test_odd_evidence_shapes_become_plain_text_and_fail(self):
        self.fields["stage"] = {"value": {"阶段": "进展"}, "page": "1", "quote": ["回购", 1]}
        self.fields["purpose"] = 123
        self.fields["funding_source"] = ["自有资金"]
        self.fields["price_cap"] = {"value": 12.5, "page": 1.0, "quote": None, "多余": {"x": 1}}
        self.fields["first_plan_date"] = {"value": "2025年3月4日", "page": True, "quote": "回购"}
        response = self.client.post("/announcements/demo-1/extract?report=true")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertFalse(body["verified"])
        self.assertEqual(set(body["problems"]), {"stage", "purpose", "funding_source", "price_cap", "first_plan_date"})
        for name in body["problems"]:
            shown = body["evidence"][name]
            with self.subTest(name=name):
                self.assertEqual(set(shown), {"value", "page", "quote", "verified", "reason"})
                self.assertIsInstance(shown["value"], str)
                self.assertIsInstance(shown["quote"], str | None)
                self.assertIsInstance(shown["page"], int | None)
                self.assertNotIsInstance(shown["page"], bool)
                self.assertIsNone(body["fields"][name])
        self.assertEqual(body["evidence"]["stage"]["value"], '{"阶段": "进展"}')
        self.assertEqual(body["evidence"]["purpose"]["value"], "123")
        self.assertEqual(self.client.post("/announcements/demo-1/extract").status_code, 422)
        # 整个回答不是对象也照样给出可展示的结果。
        self.fields = ["不是对象"]
        body = self.client.post("/announcements/demo-1/extract?report=true").json()
        self.assertEqual((body["verified"], body["errors"]), (False, ["返回的字段与回购 v1 字段字典不符"]))

    def test_unpaired_surrogates_in_plain_and_nested_evidence_are_displayable(self):
        self.fields["purpose"] = {"page": 1, "value": {"note": "\ud83d"}, "quote": "\udc00"}
        self.fields["stage"] = ["𠮷", "\ud83d"]
        for query, status in (("", 422), ("?report=true", 200)):
            response = self.client.post("/announcements/demo-1/extract" + query)
            self.assertEqual(response.status_code, status)
            evidence = response.json()["evidence"]
            self.assertEqual(evidence["purpose"]["value"], '{"note": "�"}')
            self.assertEqual(evidence["purpose"]["quote"], "�")
            self.assertEqual(evidence["stage"]["value"], '["𠮷", "�"]')
            self.assertFalse(evidence["purpose"]["verified"])
        self.connect.assert_not_called()

    def test_conflict_separates_this_run_from_what_is_stored(self):
        stored = {name: None for name in FIELDS} | {
            "id": 7, "stage": "进展", "first_plan_date": date(2025, 3, 4), "evidence": {"stage": {"value": "进展"}}}
        self.insert.return_value.fetchone.side_effect = [None, stored]
        self.fields["stage"] = {"page": 1, "value": "回购", "quote": "回购不超过1万元。"}
        body = self.client.post("/announcements/demo-1/extract").json()
        self.assertEqual((body["inserted"], body["inserted_id"]), (False, None))
        # 原有字段的含义不变：fields 是本次抽取值。
        self.assertEqual((body["fields"]["amount_upper"], body["fields"]["stage"]), ("10000", "回购"))
        self.assertEqual(body["stored"]["id"], 7)
        self.assertEqual(body["stored"]["fields"], {name: None for name in FIELDS} | {
            "stage": "进展", "first_plan_date": "2025-03-04"})
        self.assertEqual(body["stored"]["differs"], ["first_plan_date", "stage", "amount_upper"])
        self.assertEqual(body["stored"]["evidence"], {"stage": {"value": "进展"}})
        lookup = self.insert.call_args_list[1].args
        self.assertIn("fn_buyback_event_stored", lookup[0])
        self.assertEqual(lookup[1], ("demo-1", "v1", "示例模型"))

    def test_first_insert_and_unsaved_runs_have_no_stored_block(self):
        self.assertIsNone(self.client.post("/announcements/demo-1/extract").json()["stored"])
        self.assertIsNone(self.client.post("/announcements/demo-1/extract?save=false").json()["stored"])
        same = {name: None for name in FIELDS} | {"id": 7, "amount_upper": Decimal(10000), "evidence": {}}
        self.insert.return_value.fetchone.side_effect = [None, same]
        self.assertEqual(self.client.post("/announcements/demo-1/extract").json()["stored"]["differs"], [])

    def test_unknown_actual_model_is_never_stored_under_the_route_name(self):
        self.model = None
        response = self.client.post("/announcements/demo-1/extract")
        self.assertEqual(response.status_code, 502)
        body = response.json()
        self.assertEqual(body["detail"], "网关没有返回实际模型，结果没有入库")
        self.assertEqual((body["model"], body["route"], body["inserted"], body["verified"]), (None, "buyback", False, True))
        self.assertEqual(body["save_error"], body["detail"])
        self.connect.assert_not_called()
        # 只抽不存时照常返回，模型如实为空。
        unsaved = self.client.post("/announcements/demo-1/extract?save=false")
        self.assertEqual((unsaved.status_code, unsaved.json()["model"], unsaved.json()["save_error"]), (200, None, None))
