"""运维页和 Airflow 的业务入口；历史回放不开放当前运行和机器操作。"""

import hmac
import os
from datetime import datetime
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Response

from backend.common import db, effects
from backend.common.context import SHANGHAI, Context, RequestContext

from . import history
from .schema import Action, Attempt, Operation, Run

router = APIRouter(prefix="/scheduling")


def current(ctx: Context):
    if ctx.replaying:
        raise HTTPException(409, "调度操作与日志属于当前系统，请在顶部切回当前时点。")
    return ctx


Current = Annotated[RequestContext, Depends(current)]


def internal(x_scheduling_token: str = Header(default="")):
    expected = os.getenv("SCHEDULING_INTERNAL_TOKEN", "")
    if not expected or not hmac.compare_digest(expected.encode(), x_scheduling_token.encode()):
        raise HTTPException(403, "调度器凭证无效")


def live_allowed(mode):
    if mode == "live" and os.getenv("SCHEDULING_LIVE") != "1":
        raise HTTPException(409, "当前环境只开放归档演示。")


@router.post("/internal/step", dependencies=[Depends(internal), Depends(current)])
def internal_step(item: Attempt):
    from . import steps

    live_allowed(item.mode)
    try:
        return history.execute(item, lambda: steps.run_step(
            item.day, item.step, mode=item.mode, slot=item.slot), known_errors=(steps.StepError,))
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from None


@router.post("/internal/failure", dependencies=[Depends(internal), Depends(current)])
def internal_failure(item: Attempt):
    with db.connect() as conn:
        history.final_alert(conn, item)
    return {"status": "ok"}


@router.post("/runs", status_code=202, dependencies=[Depends(current)])
def trigger(body: Run):
    from . import airflow_client

    live_allowed(body.mode)
    try:
        run_id = airflow_client.trigger(body.day, body.mode, body.slot)
    except airflow_client.AirflowUnavailable as exc:
        raise HTTPException(503, "Airflow 未接受运行，请检查调度服务和连接配置。") from exc
    return {"run_id": run_id}


def perform_operation(item):
    from . import backup, steps

    def work():
        if item.step == "idempotency":
            return steps.idempotency(item.day, mode=item.mode, slot=item.slot)
        return backup.run_action(item.step)

    try:
        history.execute(item, work, known_errors=(backup.DrillError, steps.StepError))
    except RuntimeError:
        # 已写入失败原因，网页轮询据此结束。
        pass


@router.post("/actions/{action}", status_code=202, dependencies=[Depends(current)])
def operate(action: Action, body: Run, tasks: BackgroundTasks):
    if body.mode == "outage":
        raise HTTPException(422, "模拟断网只用于一次 Airflow 运行。")
    live_allowed(body.mode)
    item = Operation(**body.model_dump(), run_id=f"lesson10_{uuid4().hex}", step=action)
    tasks.add_task(perform_operation, item)
    return {"run_id": item.run_id}


@router.get("/status")
def status(ctx: Current):
    from . import airflow_client, steps

    try:
        runs = airflow_client.recent()
        airflow_error = None
    except airflow_client.AirflowUnavailable:
        runs = []
        airflow_error = "暂时连不上 Airflow，请检查调度服务。已保存的执行记录仍可查看。"
    with db.session(ctx) as conn:
        logs = history.recent_logs(conn)
        metrics = effects.read(stage="scheduling", lesson=10, history=1, conn=conn)
    return {"runs": runs, "logs": logs, "metrics": metrics, "airflow_error": airflow_error,
            "airflow_url": os.getenv("AIRFLOW_PUBLIC_URL", "http://localhost:8205").rstrip("/") + "/dags/workbench_daily",
            "archive_days": steps.available_days(), "default_day": steps.DEFAULT_DAY,
            "fast_demo": os.getenv("SCHEDULING_FAST_DEMO") == "1",
            "today": datetime.now(SHANGHAI).date(), "live": os.getenv("SCHEDULING_LIVE") == "1"}


@router.get("/readiness", dependencies=[Depends(current)])
def readiness():
    from . import airflow_client, steps

    try:
        if not airflow_client.enabled():
            raise HTTPException(503, "每日任务链仍暂停，请先启用调度。")
    except airflow_client.AirflowUnavailable as exc:
        raise HTTPException(503, str(exc)) from None
    # 读取一份已准备的真实样本，校验盘上的字节，避开扫全盘。
    if str(steps.DEFAULT_DAY) not in steps.available_days():
        raise HTTPException(503, "默认课堂日期尚未准备，请先装载样本。")
    try:
        return steps.check_sample(steps.DEFAULT_DAY)
    except steps.StepError as exc:
        raise HTTPException(503, str(exc)) from None


@router.get("/design")
def design(ctx: Current):
    from .design import render

    with db.session(ctx) as conn:
        text = render(conn)
    return Response(text, media_type="text/markdown; charset=utf-8", headers={
        "Content-Disposition": 'attachment; filename="lesson-10-design.md"'})
