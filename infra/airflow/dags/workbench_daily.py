"""第 10 课，每一步只发受限的工作台请求，业务代码在后端。"""

import logging
import os
from datetime import date, timedelta

import pendulum
from airflow.sdk import DAG, get_current_context, task
from airflow.sdk.definitions.retry_policy import RetryDecision, RetryPolicy
from airflow.sdk.exceptions import AirflowSkipException
from workbench_delivery import enqueue, post
from workbench_timetable import WorkbenchTimetable

STEPS = (
    ("catalog", "抓公告目录"), ("pdfs", "下载回购原件"), ("parse", "解析原件"),
    ("extract", "抽取字段"), ("store", "写入事件"), ("settle", "到期结算"),
    ("reconcile", "核对总数"),
)


class FixedIntervals(RetryPolicy):
    def evaluate(self, exception, try_number, max_tries, context=None):
        if try_number > 3:
            return RetryDecision.fail("三次重试已经用完")
        minutes = (5, 10, 20)[try_number - 1]
        if (context and (context["dag_run"].conf or {}).get("mode") == "outage"
                and os.environ.get("SCHEDULING_DEV") == "1"
                and os.environ.get("SCHEDULING_FAST_DEMO") == "1"):
            return RetryDecision.retry(timedelta(seconds=minutes), f"开发快演：{minutes} 秒后重试")
        return RetryDecision.retry(timedelta(minutes=minutes), f"{minutes} 分钟后重试")


def payload(context):
    run = context["dag_run"]
    conf = run.conf or {}
    # 手工触发可以没有 logical_date；按计划触发的运行只认原定的班次。
    scheduled = context.get("logical_date") or run.run_after
    shanghai = pendulum.instance(scheduled).in_timezone("Asia/Shanghai")
    day = date.fromisoformat(conf["day"]) if conf.get("day") else shanghai.date()
    mode = conf.get("mode", os.environ.get("SCHEDULING_DEFAULT_MODE", "archive"))
    if mode not in ("archive", "outage", "live"):
        raise ValueError("运行模式无效")
    if mode == "live" and os.environ.get("SCHEDULING_DEFAULT_MODE") != "live":
        raise ValueError("归档开发环境禁止访问实时来源")
    slot = conf.get("slot") or ("21:00" if shanghai.hour == 21 else "08:00")
    if slot not in ("08:00", "21:00"):
        raise ValueError("班次无效")
    ti = context["ti"]
    return {"day": day.isoformat(), "step": ti.task_id, "run_id": run.run_id,
            "attempt": ti.try_number, "mode": mode, "slot": slot}


def notify(context):
    body = payload(context)
    enqueue({**body, "detail": str(context.get("exception") or "任务最终失败")[:500]})


@task(retries=3, retry_policy=FixedIntervals(), on_failure_callback=notify,
      trigger_rule="none_failed", do_xcom_push=False)
def execute():
    context = get_current_context()
    run = context["dag_run"]
    # 休眠前调度器可能已经缓存了一个待创建的旧班次。开机时连这一班的业务也跳过。
    if run.run_type == "scheduled" and run.start_date:
        first_day = pendulum.instance(run.start_date).in_timezone("Asia/Shanghai").date() - timedelta(days=2)
        if pendulum.instance(run.logical_date).in_timezone("Asia/Shanghai").date() < first_day:
            raise AirflowSkipException("超出自动追赶的三个自然日，请按日期手工补跑")
    response = post("step", payload(context))
    message = response["message"]
    logging.getLogger(__name__).info("%s", message)
    if response["status"] == "skipped":
        raise AirflowSkipException(message)
    if response["status"] != "success":
        raise RuntimeError("工作台返回了未识别的状态")


with DAG(
    dag_id="workbench_daily",
    dag_display_name="A 股事件工作台 · 每日任务链",
    start_date=pendulum.parse(os.environ.get("SCHEDULING_FIRST_DAY", "2026-12-10"),
                              tz="Asia/Shanghai"),
    schedule=WorkbenchTimetable(), catchup=True, max_active_runs=1,
    is_paused_upon_creation=True,
    tags=["第10课"],
) as dag:
    previous = None
    for step_id, label in STEPS:
        current = execute.override(task_id=step_id, task_display_name=label)()
        if previous is not None:
            previous >> current
        previous = current
