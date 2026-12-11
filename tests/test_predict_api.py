"""网页、HTTP 路由和课前命令使用同一套业务函数，回放禁止改变状态。"""

from contextlib import nullcontext
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from backend.common import db
from backend.main import app
from backend.predict import api, rules


@pytest.mark.parametrize(
    "path,body",
    [
        ("rule", {"pool": "all"}),
        ("seal", None),
        ("audit", {"run_id": 4, "picked": ["A"]}),
        ("stress", None),
        ("weights", None),
        ("drill", None),
    ],
)
def test_all_writes_reject_replay_before_requesting_database(path, body):
    with patch.object(db, "session", side_effect=AssertionError("不可访问写库")):
        r = TestClient(app).post(
            "/predict/" + path, json=body, headers={"X-Workbench-As-Of": "2025-01-10"}
        )
    assert r.status_code == 409


def test_save_validated_rule_and_role():
    with (
        patch.object(db, "session", return_value=nullcontext("连接")),
        patch.object(rules, "save", return_value={"id": 3}) as save,
    ):
        client = TestClient(app)
        assert client.post("/predict/rule", json={"calibration_limit_pp": 101}).status_code == 422
        response = client.post(
            "/predict/rule",
            json={"pool": "all", "note": "课堂规则"},
            headers={"X-Workbench-Role": "product"},
        )
        assert response.json() == {"id": 3}
        _, form, role = save.call_args.args
        assert (form.pool, form.note, role) == ("all", "课堂规则", "product")


def test_seal_routes_version_and_conflict():
    with (
        patch.object(db, "session", return_value=nullcontext("连接")),
        patch.object(
            api.backtest, "open_seal", side_effect=ValueError("这段日期已开封")
        ) as opening,
    ):
        r = TestClient(app).post("/predict/seal?pool=all&features=extract")
        assert r.status_code == 409
        opening.assert_called_once_with("连接", "research", pool="all", feature_set="extract")


def test_rule_history_in_database_and_replay():
    import os
    from datetime import timedelta

    import psycopg
    from psycopg.rows import dict_row

    dsn = os.getenv("WORKBENCH_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("需要专用测试库")
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        try:
            conn.execute("SET LOCAL ROLE fw_app")
            before = rules.latest(conn)
            first = rules.save(conn, rules.RuleChoices(pool="all", note="课堂演练"), "product")
            assert rules.latest(conn)["id"] == first["id"]
            db.apply_context(conn, as_of=first["created_at"] - timedelta(microseconds=1))
            assert rules.latest(conn)["id"] == before["id"]
        finally:
            conn.rollback()
