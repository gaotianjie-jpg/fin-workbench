"""不安装调度器也可检验工作台与 Airflow 3 的接口约定。镜像内另验真实 DAG。"""

from datetime import date
from unittest.mock import patch

import httpx
import pytest

from backend.scheduling import airflow_client as client


def test_trigger_replays_selected_day_and_assigns_distinct_runs():
    sent = []

    def accept(method, path, *, json):
        assert method == "POST" and path == client.DAG + "/dagRuns"
        assert json["conf"] == {"day": "2026-11-16", "mode": "outage", "slot": "08:00"}
        assert json["logical_date"] is None
        sent.append(json["dag_run_id"])
        return {"dag_run_id": sent[-1]}

    with patch.object(client, "_request", accept):
        a = client.trigger(date(2026, 11, 16), "outage", "08:00")
        b = client.trigger(date(2026, 11, 16), "outage", "08:00")
    assert a != b


def test_recent_uses_original_slot_across_utc_midnight_and_manual_override():
    scheduled = {"dag_run_id": "one", "state": "success", "logical_date": "2026-12-10T00:00:00Z",
                 "start_date": "2026-12-12T00:00:00Z", "end_date": None}
    manual = {"dag_run_id": "two", "state": "queued", "logical_date": None,
              "run_after": "2026-12-10T19:00:00Z", "conf": {"day": "2026-11-16", "slot": "21:00",
                                                            "mode": "outage"}}
    instances = [{"dag_run_id": "two", "task_id": "catalog", "state": "up_for_retry",
                  "start_date": None, "try_number": 2, "duration": None}]
    with patch.object(client, "_request", side_effect=[
        {"dag_runs": [manual, scheduled]}, {"task_instances": instances},
    ]) as call:
        a, b = client.recent()
    assert (a["day"], a["slot"], a["mode"]) == ("2026-11-16", "21:00", "outage")
    assert (b["day"], b["slot"]) == ("2026-12-10", "08:00")
    assert a["tasks"]["catalog"] == {"state": "up_for_retry", "retries": 0, "duration_seconds": None}
    call.assert_any_call("GET", client.DAG + "/dagRuns",
                                 params={"limit": 14, "order_by": "-run_after"})


def test_rest_never_exposes_secrets_in_failure(monkeypatch):
    monkeypatch.setenv("SCHEDULING_LOCAL_LOGIN", "true")
    real_client = httpx.Client

    def server(req):
        if req.url.path == "/auth/token":
            return httpx.Response(201, json={"access_token": "unit-test"})
        assert req.headers["Authorization"] == "Bearer unit-test"
        return httpx.Response(403, text="private server response")

    with patch.object(client.httpx, "Client", lambda **kw: real_client(
        **kw, transport=httpx.MockTransport(server)
    )), pytest.raises(client.AirflowUnavailable, match="403") as exc:
        client.recent()
    assert "private" not in str(exc.value)
    assert "unit-test" not in str(exc.value)


def test_failure_survives_backend_downtime(tmp_path, monkeypatch):
    from importlib.util import module_from_spec, spec_from_file_location
    from pathlib import Path

    spec = spec_from_file_location("delivery", Path("infra/airflow/plugins/workbench_delivery.py"))
    delivery = module_from_spec(spec)
    spec.loader.exec_module(delivery)
    monkeypatch.setenv("AIRFLOW_HOME", str(tmp_path))
    notice = {"run_id": "demo", "step": "catalog", "attempt": 4}
    with patch.object(delivery, "post", side_effect=ConnectionError("unavailable")):
        delivery.enqueue(notice)
        delivery.flush()
    assert len(list(delivery.outbox().glob("*.json"))) == 1
    with patch.object(delivery, "post", return_value={"status": "ok"}) as send:
        delivery.flush()
        delivery.flush()
    send.assert_called_once_with("failure", notice)
    assert not list(delivery.outbox().glob("*.json"))
