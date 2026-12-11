"""字段字典的离线测试：选项字段的核对和对齐、字典校验、发给模型的选项、和抽取服务的衔接。样例都是虚构的。"""

import json
import unittest
from contextlib import ExitStack
from decimal import Decimal
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from backend import main
from backend.buyback import FIELDS
from backend.common import llm
from backend.common.prompts import Prompt
from backend.extraction import dictionary as dictionaries
from backend.extraction import service

PAGES = ["示例公司关于回购股份进展的公告\n资金来源为公司自有资金及股票回购专项贷款。\n回购不超过1万元。", "第二页"]
OPTIONS = dictionaries.BUILTIN[dictionaries.SUGGESTED]
TITLE = "示例公司关于回购股份进展的公告"
FUNDING = "资金来源为公司自有资金及股票回购专项贷款。"


def answer(**changed):
    return {**dict.fromkeys(FIELDS), **changed}


class ChoiceCheckTests(unittest.TestCase):
    def test_option_with_a_verbatim_quote_passes_even_if_the_word_is_not_in_the_quote(self):
        checked = dictionaries.check(PAGES, answer(
            stage={"value": "进展", "page": 1, "quote": TITLE},
            funding_source={"value": ["回购专项贷款", "自有资金"], "page": 1, "quote": FUNDING},
            amount_upper={"value": "1万元", "page": 1, "quote": "回购不超过1万元。"}), OPTIONS)
        self.assertTrue(checked.passed, checked.reasons)
        # 多选按选项在字典里的先后连起来，和模型给的顺序无关。
        self.assertEqual(checked.values["funding_source"], "自有资金；回购专项贷款")
        self.assertEqual(checked.evidence["funding_source"]["value"], ["自有资金", "回购专项贷款"])
        self.assertEqual((checked.values["stage"], checked.evidence["stage"]["value"]), ("进展", "进展"))
        self.assertEqual(checked.values["amount_upper"], Decimal(10000))

    def test_choice_evidence_carries_the_quote_position_in_utf16_units(self):
        # 原句前面放一个占两个 UTF-16 码元的字，位置要按码元数，网页才能直接切页文字。
        page = "𠮷示例公司公告\n" + TITLE + "\n" + FUNDING
        checked = dictionaries.check([page], answer(
            stage={"value": "进展", "page": 1, "quote": TITLE},
            funding_source={"value": ["自有资金"], "page": 1, "quote": "资金来源为公司 自有资金"}), OPTIONS)
        units = page.encode("utf-16-le")
        stage = checked.evidence["stage"]
        self.assertEqual(units[2 * stage["quote_start"]:2 * stage["quote_end"]].decode("utf-16-le"), TITLE)
        self.assertEqual(stage["quote_start"], page.index(TITLE) + 1)
        self.assertNotIn("value_start", stage)
        # 原句和页文字只差空白：不对齐就不过，对齐后给出页文字里的原样写法和它的位置。
        self.assertEqual(checked.problems, {"funding_source": "funding_source 的原句未在指定页找到"})
        aligned, changed = dictionaries.align([page], answer(
            funding_source={"value": ["自有资金"], "page": 1, "quote": "资金来源为公司 自有资金"}), OPTIONS)
        funding = dictionaries.check([page], aligned, OPTIONS).evidence["funding_source"]
        self.assertEqual(changed, {"funding_source"})
        self.assertEqual(funding["quote"], "资金来源为公司自有资金")
        self.assertEqual(units[2 * funding["quote_start"]:2 * funding["quote_end"]].decode("utf-16-le"), funding["quote"])

    def test_value_outside_the_options_is_refused(self):
        checked = dictionaries.check(PAGES, answer(stage={"value": "实施中", "page": 1, "quote": TITLE}), OPTIONS)
        self.assertEqual(checked.problems, {"stage": "stage 的值“实施中”不在字典 ref-options 的选项里"})
        self.assertIsNone(checked.values["stage"])
        self.assertFalse(checked.evidence["stage"]["verified"])

    def test_quote_must_still_be_on_the_page(self):
        for item, reason in (
            ({"value": "进展", "page": 1, "quote": "示例公司回购进展"}, "stage 的原句未在指定页找到"),
            ({"value": "进展", "page": 2, "quote": TITLE}, "stage 的原句未在指定页找到"),
            ({"value": "进展", "page": 1}, "stage 缺少字段值、页码或原句"),
            ("进展", "stage 缺少字段值、页码或原句"),
        ):
            with self.subTest(item=item):
                checked = dictionaries.check(PAGES, answer(stage=item), OPTIONS)
                self.assertEqual(checked.problems, {"stage": reason})

    def test_single_choice_takes_one_option_and_odd_shapes_fail_cleanly(self):
        for value, reason in ((["进展", "完成"], "stage 只能选一个选项"), ([], "stage 的值要填选项"),
                              (3, "stage 的值要填选项"), ({"a": 1}, "stage 的值要填选项")):
            with self.subTest(value=value):
                checked = dictionaries.check(PAGES, answer(stage={"value": value, "page": 1, "quote": TITLE}), OPTIONS)
                self.assertEqual(checked.problems, {"stage": reason})
                json.dumps(checked.evidence, ensure_ascii=False)  # 怎么怪的值都要能展示
        one = dictionaries.check(PAGES, answer(stage={"value": ["进展"], "page": 1, "quote": TITLE}), OPTIONS)
        self.assertEqual(one.values["stage"], "进展")

    def test_base_dictionary_keeps_the_original_rule(self):
        item = {"value": "进展", "page": 1, "quote": "示例公司关于回购股份的公告"}
        for dictionary in (None, dictionaries.BUILTIN[dictionaries.BASE]):
            with self.subTest(dictionary=dictionary):
                checked = dictionaries.check(["示例公司关于回购股份的公告"], answer(stage=item), dictionary)
                self.assertEqual(checked.problems, {"stage": "stage 的字段值未逐字出现在原句中"})

    def test_missing_or_extra_keys_are_still_reported(self):
        response = answer(stage={"value": "进展", "page": 1, "quote": TITLE})
        del response["purpose"]
        checked = dictionaries.check(PAGES, response, OPTIONS)
        self.assertFalse(checked.passed)
        self.assertEqual(len(checked.errors), 1)

    def test_align_only_touches_whitespace_in_the_quote(self):
        slipped = answer(funding_source={"value": ["自有资金"], "page": 1, "quote": "资金来源为公司 自有资金及股票回购专项贷款"},
                         stage={"value": "进展", "page": 1, "quote": "示例公司关于回购股份完成的公告"})
        aligned, changed = dictionaries.align(PAGES, slipped, OPTIONS)
        self.assertEqual(changed, {"funding_source"})
        self.assertEqual(aligned["funding_source"]["quote"], "资金来源为公司自有资金及股票回购专项贷款")
        checked = dictionaries.check(PAGES, aligned, OPTIONS)
        self.assertEqual(list(checked.problems), ["stage"])  # 内容不同的原句对不回来，照样不过


class DictionarySpecTests(unittest.TestCase):
    def spec(self):
        return json.loads(json.dumps(OPTIONS.spec))

    def test_builtin_versions(self):
        self.assertEqual(dictionaries.BUILTIN[dictionaries.BASE].choices(), {})
        choices = OPTIONS.choices()
        self.assertEqual(set(choices), {"stage", "purpose", "funding_source"})
        self.assertFalse(choices["stage"]["multiple"])
        self.assertTrue(choices["funding_source"]["multiple"])
        self.assertEqual(dictionaries.validate(self.spec()), OPTIONS.spec)

    def test_validate_refuses_bad_options_with_a_plain_reason(self):
        cases = {"重复": ["预案", "预案"], "分号": ["预案；进展", "完成"], "2 到 30": ["预案"], "不能为空": ["预案", " "]}
        for word, options in cases.items():
            with self.subTest(word=word):
                spec = self.spec()
                spec["fields"]["stage"]["options"] = options
                with self.assertRaises(dictionaries.DictionaryUnavailable) as raised:
                    dictionaries.validate(spec)
                self.assertEqual(raised.exception.status_code, 422)
                self.assertIn(word, raised.exception.detail)
        broken = self.spec()
        del broken["fields"]["price_cap"]
        with self.assertRaises(dictionaries.DictionaryUnavailable):
            dictionaries.validate(broken)

    def test_money_and_date_fields_cannot_be_turned_into_options(self):
        spec = self.spec()
        spec["fields"]["amount_upper"].update(kind="choice", options=["1亿元", "2亿元"])
        spec["fields"]["purpose"]["kind"] = "text"
        cleaned = dictionaries.validate(spec)
        self.assertEqual(cleaned["fields"]["amount_upper"]["kind"], "money")
        self.assertNotIn("options", cleaned["fields"]["amount_upper"])
        self.assertEqual(cleaned["fields"]["purpose"]["kind"], "text")

    def test_model_is_told_the_options_only_when_there_are_some(self):
        base = json.loads(service.build_messages("提示词", ["一页"])[1]["content"])
        self.assertNotIn("只能从给定选项里选的字段", base)
        told = json.loads(service.build_messages("提示词", ["一页"], OPTIONS)[1]["content"])
        block = told["只能从给定选项里选的字段"]
        self.assertEqual(block["stage"]["选项"], OPTIONS.spec["fields"]["stage"]["options"])
        self.assertEqual((block["stage"]["可以多选"], block["purpose"]["可以多选"]), (False, True))
        self.assertEqual(told["输出字段"], list(FIELDS))

    def test_without_a_database_only_builtin_pairs_are_known(self):
        with patch.dict("os.environ", {}, clear=False) as env:
            env.pop("DATABASE_URL", None)
            self.assertEqual(dictionaries.for_prompt("ref").version, "v0")
            self.assertEqual(dictionaries.for_prompt("ref-options").version, "ref-options")
            self.assertEqual(dictionaries.for_prompt("v1").version, "v0")


class ExtractionWithDictionaryTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.client = self.stack.enter_context(TestClient(main.app))
        raw = {"announcement_id": "demo-1", "security_code": "000000.SZ", "code_needs_review": False,
               "topic": "share_buyback", "available_at": None}
        self.stack.enter_context(patch.object(service, "load_announcement", return_value=raw))
        write = MagicMock()
        self.execute = write.__enter__.return_value.execute
        self.execute.return_value.fetchone.return_value = {"id": 7}
        self.stack.enter_context(patch.object(service.db, "connect", return_value=write))
        self.stack.enter_context(patch.object(
            service.prompts, "get", return_value=Prompt("buyback_extract", "v1", "只输出 JSON", "db")))
        self.stack.enter_context(patch.object(service, "require_pdf_volume"))
        self.stack.enter_context(patch.object(service, "read_pages", return_value=PAGES))
        self.fields = answer(stage={"value": "进展", "page": 1, "quote": TITLE},
                             funding_source={"value": ["自有资金", "回购专项贷款"], "page": 1, "quote": FUNDING})
        self.gateway = self.stack.enter_context(patch.object(service.llm, "chat"))
        self.gateway.side_effect = lambda messages, **options: llm.LLMResult(
            text="", route=options["route"], purpose=options["purpose"], trace_id=options["trace_id"],
            data=self.fields, model="示例模型", input_tokens=120, output_tokens=30, reasoning_tokens=0,
            cost_usd=Decimal("0.0012"), total_ms=800)

    def test_named_dictionary_is_used_for_messages_checking_and_the_record(self):
        response = self.client.post("/announcements/demo-1/extract?dictionary_version=ref-options")
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual((body["dictionary_version"], body["verified"]), ("ref-options", True))
        self.assertEqual(body["fields"]["funding_source"], "自有资金；回购专项贷款")
        sent = json.loads(self.gateway.call_args.args[0][1]["content"])
        self.assertIn("只能从给定选项里选的字段", sent)
        statements = [call.args[0] for call in self.execute.call_args_list]
        self.assertEqual(len(statements), 2)
        self.assertIn("buyback_event_dictionary", statements[1])
        self.assertEqual(self.execute.call_args_list[1].args[1], (7, "ref-options"))
        self.assertEqual(self.execute.call_args_list[0].args[1]["stage"], "进展")

    def test_default_stays_on_the_base_dictionary(self):
        response = self.client.post("/announcements/demo-1/extract?report=true")
        body = response.json()
        self.assertEqual(body["dictionary_version"], "v0")
        self.assertEqual(body["problems"]["funding_source"], "funding_source 的字段值未逐字出现在原句中")
        self.execute.assert_not_called()

    def test_unknown_dictionary_stops_before_the_gateway(self):
        with patch.object(dictionaries, "get", side_effect=dictionaries.DictionaryUnavailable(404, "找不到字段字典的版本 v9")):
            response = self.client.post("/announcements/demo-1/extract?dictionary_version=v9")
        self.assertEqual((response.status_code, response.json()["detail"]), (404, "找不到字段字典的版本 v9"))
        self.gateway.assert_not_called()


class DeskApiTests(unittest.TestCase):
    """事件雷达的接口：筛选条件怎么拼进查询。数据库用替身。"""

    def setUp(self):
        from backend.extraction import desk_api

        self.desk = desk_api
        self.client = TestClient(main.app)
        self.addCleanup(self.client.close)
        self.conn = MagicMock()
        self.conn.execute.return_value.fetchall.return_value = []
        self.conn.execute.return_value.fetchone.return_value = {"n": 0}
        session = MagicMock()
        session.__enter__.return_value = self.conn
        patcher = patch.object(desk_api.db, "session", return_value=session)
        self.session = patcher.start()
        self.addCleanup(patcher.stop)

    def query(self):
        return self.conn.execute.call_args_list[0].args

    def test_radar_only_lists_buyback_announcements_visible_at_the_replay_time(self):
        response = self.client.get("/buyback/radar")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"items": [], "has_more": False, "offset": 0, "total": 0})
        statement, values = self.query()
        self.assertIn("a.topic = 'share_buyback'", statement)
        self.assertIn("a.available_at <= app_as_of()", statement)
        self.assertIn("fn_buyback_events_as_of(app_as_of())", statement)
        self.assertEqual(values["limit"], 31)

    def test_filters_become_bound_values_not_sql_text(self):
        self.client.get("/buyback/radar", params={
            "stage": "进展'; DROP TABLE x; --", "funding_source": "自有资金", "amount_min": 5000,
            "amount_max": 20000, "extracted": "true", "security_code": "000001", "q": "100%_方案"})
        statement, values = self.query()
        self.assertNotIn("DROP TABLE", statement)
        self.assertEqual(values["stage"], "进展'; DROP TABLE x; --")
        self.assertEqual((values["amount_min"], values["amount_max"]), (50000000, 200000000))
        self.assertEqual(values["funding"], "自有资金")
        self.assertEqual(values["q"], "%100\\%\\_方案%")
        self.assertIn("e.id IS NOT NULL", statement)

    def test_industry_filter_uses_the_codes_from_market_data(self):
        with patch.object(self.desk, "industries", return_value={"000001.SZ": "银行", "600000.SH": "银行", "300001.SZ": "电子"}):
            self.client.get("/buyback/radar", params={"industry": "银行"})
            facets = self.client.get("/buyback/radar/facets").json()
        self.assertEqual(sorted(self.query()[1]["codes"]), ["000001.SZ", "600000.SH"])
        self.assertEqual(facets["industries"], ["电子", "银行"])

    def test_no_market_data_means_no_industry_choices(self):
        with patch.object(self.desk, "industries", return_value={}):
            self.assertEqual(self.client.get("/buyback/radar/facets").json()["industries"], [])

    def test_bad_amount_is_refused(self):
        self.assertEqual(self.client.get("/buyback/radar", params={"amount_min": -1}).status_code, 422)
