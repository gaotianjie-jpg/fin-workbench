"""宿主工作台调用 Airflow 3 的公开 REST API。凭证只在后端传递。"""

import os
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx

DAG = "/api/v2/dags/workbench_daily"
SHANGHAI = ZoneInfo("Asia/Shanghai")


class AirflowUnavailable(RuntimeError):
    pass


def _request(method, path, **kwargs):
    base = os.getenv("SCHEDULING_AIRFLOW_URL", "http://127.0.0.1:8205")
    try:
        with httpx.Client(base_url=base, timeout=10, trust_env=False) as client:
            if os.getenv("SCHEDULING_LOCAL_LOGIN") == "true":
                token_response = client.get("/auth/token")
            else:
                password = os.getenv("SCHEDULING_AIRFLOW_PASSWORD")
                if not password:
                    raise AirflowUnavailable("尚未配置 Airflow 的工作台登录凭证")
                token_response = client.post("/auth/token", json={
                    "username": os.getenv("SCHEDULING_AIRFLOW_USER", "operator"),
                    "password": password,
                })
            token_response.raise_for_status()
            token = token_response.json()["access_token"]
            response = client.request(method, path, headers={
                "Authorization": f"Bearer {token}",
            }, **kwargs)
            response.raise_for_status()
            return response.json()
    except httpx.HTTPStatusError as exc:
        raise AirflowUnavailable(f"Airflow 返回 HTTP {exc.response.status_code}，请检查服务和权限") from None
    except (httpx.RequestError, KeyError, ValueError):
        raise AirflowUnavailable("无法读取 Airflow 接口，请检查调度服务") from None


def trigger(day, mode, slot):
    identifier = f"manual__lesson10_{uuid.uuid4().hex}"
    data = _request("POST", DAG + "/dagRuns", json={
        "dag_run_id": identifier, "logical_date": None,
        "conf": {"day": str(day), "mode": mode, "slot": slot},
    })
    return data["dag_run_id"]


def recent():
    data = _request("GET", DAG + "/dagRuns", params={"limit": 14, "order_by": "-run_after"})
    # 批量接口的两个路径占位都必须填 ~。未启动任务也有一行，尚未走到后端时仍能显示状态。
    run_ids = [run["dag_run_id"] for run in data["dag_runs"]]
    if not run_ids:
        return []
    batch = _request("POST", "/api/v2/dags/~/dagRuns/~/taskInstances/list", json={
        "dag_ids": ["workbench_daily"], "dag_run_ids": run_ids, "page_limit": 100,
    })
    tasks = {run_id: {} for run_id in run_ids}
    for row in batch["task_instances"]:
        attempts = row["try_number"] or 0
        # up_for_retry 记录已经分配了下一尝试的序号，该次尚未真正开始。
        if row["state"] in ("up_for_retry", "queued", "scheduled") and not row["start_date"]:
            attempts = max(0, attempts - 1)
        tasks[row["dag_run_id"]][row["task_id"]] = {
            "state": row["state"], "retries": max(0, attempts - 1),
            "duration_seconds": row.get("duration"),
        }
    output = []
    for run in data["dag_runs"]:
        conf = run.get("conf") or {}
        moment = datetime.fromisoformat(run.get("logical_date") or run["run_after"])
        shanghai = moment.astimezone(SHANGHAI)
        output.append({
            "run_id": run["dag_run_id"], "state": run["state"],
            "day": conf.get("day") or shanghai.date().isoformat(),
            "slot": conf.get("slot") or ("21:00" if shanghai.hour == 21 else "08:00"),
            "mode": conf.get("mode") or os.getenv("SCHEDULING_DEFAULT_MODE", "archive"),
            "start_date": run.get("start_date"), "end_date": run.get("end_date"),
            "tasks": tasks[run["dag_run_id"]],
        })
    return output


def enabled():
    """课前检查从调度器读取真实暂停状态。"""
    return _request("GET", DAG)["is_paused"] is False
