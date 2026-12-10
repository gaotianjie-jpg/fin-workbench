"""网关管理的离线测试：LiteLLM 的管理接口用 httpx.MockTransport 顶替，数据库用替身。"""

import json
import os
import unittest
from unittest.mock import MagicMock, patch

import httpx
from fastapi.testclient import TestClient

from backend import main
from backend.gateway import admin, api

APP = "sk-app-0123456789abcd"
MASTER = "sk-master-0123456789abcd"
ROW = {"token": "hash-app", "key_name": "sk-...abcd", "key_alias": "fin-workbench-app", "spend": 0.5,
       "max_budget": 1.0, "budget_duration": "1d", "budget_reset_at": "2026-12-11T16:00:00+00:00",
       "rpm_limit": 60, "tpm_limit": None, "models": [], "blocked": None}
OTHER = {**ROW, "token": "hash-batch", "key_alias": "backfill", "key_name": "sk-...zzzz"}


class GatewayAdminTests(unittest.TestCase):
    def setUp(self):
        self.calls = []

        def handler(request):
            self.calls.append(request)
            key = request.headers["authorization"].removeprefix("Bearer ")
            if request.url.path == "/key/info" and key == APP:
                return httpx.Response(200, json={"key": "hash-app", "info": {**ROW, "token": None}})
            if key != MASTER:
                return httpx.Response(401, json={"error": {"message": "invalid key"}})
            if request.url.path == "/key/list":
                return httpx.Response(200, json={"keys": [ROW, OTHER], "total_pages": 1})
            if request.url.path == "/key/update":
                body = json.loads(request.content)
                return httpx.Response(200, json={**ROW, **body})
            return httpx.Response(404, json={"error": {"message": "not found"}})

        self.env = {"LITELLM_API_KEY": APP, "LITELLM_BASE_URL": "http://gateway.invalid/v1",
                    "LITELLM_MASTER_KEY": MASTER}
        for item in (patch.dict(os.environ, self.env),
                     patch.object(admin, "TRANSPORT", httpx.MockTransport(handler))):
            item.start()
            self.addCleanup(item.stop)
        os.environ.pop("LITELLM_ADMIN_URL", None)
        self.client = TestClient(main.app)
        self.addCleanup(self.client.close)

    def test_admin_url_drops_the_v1_suffix(self):
        self.assertEqual(admin.base_url(), "http://gateway.invalid")

    def test_keys_are_listed_with_the_app_key_first_and_no_secret(self):
        body = self.client.get("/gateway/keys").json()
        self.assertTrue(body["can_manage"])
        self.assertEqual([item["alias"] for item in body["keys"]], ["fin-workbench-app", "backfill"])
        self.assertEqual([item["is_app"] for item in body["keys"]], [True, False])
        self.assertEqual((body["keys"][0]["max_budget"], body["keys"][0]["rpm_limit"]), (1.0, 60))
        text = json.dumps(body)
        self.assertNotIn(APP, text)
        self.assertNotIn(MASTER, text)

    def test_without_the_master_key_the_app_key_is_shown_read_only(self):
        with patch.dict(os.environ, {"LITELLM_MASTER_KEY": ""}):
            body = self.client.get("/gateway/keys").json()
            refused = self.client.post("/gateway/keys/hash-app/limits", json={"rpm_limit": 3})
        self.assertFalse(body["can_manage"])
        self.assertEqual([item["alias"] for item in body["keys"]], ["fin-workbench-app"])
        self.assertIn("LITELLM_MASTER_KEY", body["notice"])
        self.assertEqual(refused.status_code, 503)

    def test_changing_limits_calls_the_gateway_and_leaves_a_record(self):
        write = MagicMock()
        with patch.object(api.db, "connect", return_value=write):
            response = self.client.post("/gateway/keys/hash-app/limits", json={
                "max_budget": 2, "budget_duration": "1d", "rpm_limit": 3})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["rpm_limit"], 3)
        sent = json.loads(self.calls[-1].content)
        self.assertEqual(sent, {"key": "hash-app", "max_budget": 2.0, "budget_duration": "1d", "rpm_limit": 3})
        values = write.__enter__.return_value.execute.call_args.args[1]
        self.assertEqual((values[0], values[1], values[4]), ("hash-app", "fin-workbench-app", "research"))
        self.assertEqual(values[2].obj, {"max_budget": 1.0, "budget_duration": "1d", "rpm_limit": 60})
        self.assertEqual(values[3].obj, {"max_budget": 2.0, "budget_duration": "1d", "rpm_limit": 3})

    def test_unknown_key_and_bad_values_are_refused_before_any_change(self):
        with patch.object(api.db, "connect") as connect:
            self.assertEqual(self.client.post("/gateway/keys/nope/limits", json={}).status_code, 404)
            for body in ({"rpm_limit": 0}, {"max_budget": -1}, {"budget_duration": "3h"}):
                with self.subTest(body=body):
                    response = self.client.post("/gateway/keys/hash-app/limits", json=body)
                    self.assertEqual(response.status_code, 422)
        connect.assert_not_called()
        self.assertFalse([call for call in self.calls if call.url.path == "/key/update"])
