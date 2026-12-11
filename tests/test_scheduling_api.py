import os
from datetime import date
from unittest.mock import patch

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from backend import main
from backend.common import alerts
from backend.scheduling import airflow_client, history
from backend.scheduling.schema import Attempt

client = TestClient(main.app)
day = "2026-11-16"
body = {"day": day, "mode": "archive", "slot": "21:00"}


@pytest.mark.parametrize("path", [
    "/runs", "/actions/backup", "/actions/restore-drill", "/actions/backup-clean", "/actions/idempotency",
])
def test_replay_blocks_actions(path):
    response = client.post("/scheduling" + path, json=body, headers={"X-Workbench-As-Of": day})
    assert response.status_code == 409


@pytest.mark.parametrize("path", ["/status", "/design", "/readiness"])
def test_replay_blocks_current_data(path):
    response = client.get("/scheduling"+path, headers={"X-Workbench-As-Of": day})
    assert response.status_code == 409 and response.headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("path", ["/internal/step", "/internal/failure"])
def test_internal_callbacks_respect_replay(path, monkeypatch):
    monkeypatch.setenv("SCHEDULING_INTERNAL_TOKEN", "test-only")
    payload = {**body, "step": "catalog", "run_id": "test", "attempt": 1}
    response = client.post("/scheduling" + path, json=payload, headers={
        "X-Workbench-As-Of": day, "X-Scheduling-Token": "test-only",
    })
    assert response.status_code == 409


@pytest.mark.parametrize("mode", ["archive", "outage"])
def test_manual_runs_use_selected_date_and_one_run_mode(mode):
    with patch.object(airflow_client, "trigger", return_value="isolated") as trigger:
        result = client.post("/scheduling/runs", json={**body, "mode": mode})
    assert result.status_code == 202
    trigger.assert_called_once_with(date.fromisoformat(day), mode, "21:00")


def test_browser_cannot_execute_internal_step():
    assert client.post("/scheduling/internal/step", json={**body,"step":"catalog","run_id":"1","attempt":1}).status_code == 403


@pytest.mark.parametrize("action", ["backup", "restore-drill", "backup-clean", "idempotency"])
def test_action_runs_in_background(action):
    with patch("backend.scheduling.api.perform_operation") as work:
        result = client.post("/scheduling/actions/"+action, json=body)
    assert result.status_code == 202
    assert work.call_args.args[0].step == action
    assert work.call_args.args[0].run_id == result.json()["run_id"]


def test_final_failure_fires_only_once_and_preserves_attempts():
    url = os.getenv("WORKBENCH_TEST_DATABASE_URL")
    if not url:
        pytest.skip("需一次性 PostgreSQL")
    item = Attempt(**body,step="catalog",attempt=4,run_id="scenario-test-105")
    with psycopg.connect(url, row_factory=dict_row) as conn:
        try:
            conn.execute("SET LOCAL ROLE fw_app")
            history.append(conn, item, "failed", "模拟断网", elapsed=31)
            history.final_alert(conn, item)
            history.final_alert(conn, item)
            alert = conn.execute("SELECT id FROM alerts WHERE dedup_key=%s",
                                 ("scheduling:scenario-test-105:catalog",)).fetchone()
            alerts.ack(alert["id"], conn=conn)
            history.final_alert(conn, item.model_copy(update={"attempt": 5}))
            row = conn.execute("SELECT count(*) n, max(detail) detail FROM alerts WHERE dedup_key=%s",
                               ("scheduling:scenario-test-105:catalog",)).fetchone()
            assert row["n"] == 1 and "模拟断网" in row["detail"]
            logs = [r for r in history.recent_logs(conn) if r["run_id"] == item.run_id]
            assert [(r["state"],r["attempt"]) for r in logs] == [("alert",4),("failed",4)]
        finally:
            conn.rollback()


def test_design_uses_measured_table_results_and_cleanup_from_same_drill():
    from datetime import datetime
    from unittest.mock import Mock

    from backend.common.context import SHANGHAI
    from backend.scheduling.design import render

    conn = Mock()
    conn.execute.return_value.fetchall.return_value = [
        {"step":"restore-drill", "result":{"backup_id":"sample", "bytes":456, "tables":{
            "public.example":{"before":9,"after":8,"identical":False}}}},
        {"step":"backup-clean", "result":{"backup_id":"another","cleaned_at":"其他演练的时间"}},
    ]
    stamp = datetime(2026, 1, 1, tzinfo=SHANGHAI)
    conn.execute.return_value.fetchone.return_value = {
        "day":date(2026,1,1), "started":stamp, "fired":stamp.replace(minute=1), "run_id":"test",
    }
    with patch("backend.scheduling.design.effects.read",return_value=[]):
        document = render(conn)
    assert "| public.example | 9 | 8 | 有差异 |" in document
    assert "60.0 秒" in document and "其他演练的时间" not in document
