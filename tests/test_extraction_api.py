"""通过 HTTP 入口验证抽取写入及失败边界，网关和数据库均用替身。"""

import unittest
from contextlib import ExitStack
from importlib.util import find_spec
from unittest.mock import MagicMock, patch

from backend.buyback import FIELDS
from backend.catalog.pdf_volume import VolumeUnavailable


@unittest.skipUnless(
    all(find_spec(module) is not None for module in ("fastapi", "psycopg", "pdfplumber", "httpx")),
    "未安装后端运行依赖",
)
class ExtractionApiTests(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient

        from backend import main

        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.client = self.stack.enter_context(TestClient(main.app))
        self.raw = {
            "announcement_id": "demo-1",
            "security_code": "000000.SZ",
            "code_needs_review": False,
            "topic": "share_buyback",
        }
        read = MagicMock()
        read.__enter__.return_value.execute.return_value.fetchone.return_value = self.raw
        write = MagicMock()
        self.insert = write.__enter__.return_value.execute
        self.insert.return_value.fetchone.return_value = {"id": 1}
        self.connect = self.stack.enter_context(
            patch.object(main, "connection", side_effect=[read, write])
        )
        self.prompt = self.stack.enter_context(patch.object(main, "PROMPT"))
        self.prompt.read_text.return_value = "学习者编写的测试提示词"
        self.require_volume = self.stack.enter_context(patch.object(main, "require_pdf_volume"))
        self.stack.enter_context(
            patch.object(main, "archive_pages", return_value=["回购不超过1万元。"])
        )
        self.gateway = self.stack.enter_context(patch.object(main, "call_gateway"))
        self.fields = dict.fromkeys(FIELDS)
        self.fields["amount_upper"] = {"page": 1, "value": "1万元", "quote": "回购不超过1万元。"}
        self.gateway.return_value = ("示例模型", self.fields)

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
        self.assertNotIn("available_at", record)

    def test_unverified_code_stops_before_gateway(self):
        self.raw.update(security_code="910001", code_needs_review=True)
        response = self.client.post("/announcements/demo-1/extract")
        self.assertEqual(response.status_code, 409)
        self.assertIn("代码待核实", response.json()["detail"])
        self.gateway.assert_not_called()

    def test_placeholder_stops_before_gateway(self):
        self.prompt.read_text.return_value = "【占位】第 2 课写"
        self.assertEqual(self.client.post("/announcements/demo-1/extract").status_code, 409)
        self.gateway.assert_not_called()
        self.assertEqual(self.connect.call_count, 1)

    def test_missing_volume_returns_503_before_prompt_or_gateway(self):
        self.require_volume.side_effect = VolumeUnavailable()
        response = self.client.post("/announcements/demo-1/extract")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["detail"], "请插上 Lexar 外置盘")
        self.prompt.read_text.assert_not_called()
        self.gateway.assert_not_called()

    def test_bad_evidence_stops_before_insert(self):
        self.fields["amount_upper"]["quote"] = "回购不超过9万元。"
        self.assertEqual(self.client.post("/announcements/demo-1/extract").status_code, 422)
        self.assertEqual(self.connect.call_count, 1)
