"""由 make lesson-10-airflow-check 在官方镜像执行，核对真实调度对象与时间边界。"""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pendulum
from airflow.sdk.exceptions import AirflowSkipException
from airflow.timetables.base import DataInterval, TimeRestriction
from workbench_daily import STEPS, FixedIntervals, dag, execute, payload

ids = [key for key, _ in STEPS]
assert dag.catchup and dag.max_active_runs == 1 and dag.is_paused_upon_creation
assert list(dag.task_ids) == ids and len(ids) == 7
for i, key in enumerate(ids):
    task = dag.get_task(key)
    assert task.upstream_task_ids == (set() if i == 0 else {ids[i - 1]})
    assert task.trigger_rule == "none_failed"
    assert task.retries == 3 and task.on_failure_callback

for n, minutes in enumerate((5, 10, 20), 1):
    assert FixedIntervals().evaluate(Exception(), n, 3).retry_delay == timedelta(minutes=minutes)
assert FixedIntervals().evaluate(Exception(), 4, 3).action.value == "fail"

now = pendulum.datetime(2026, 12, 11, 8, 30, tz="Asia/Shanghai")
old = now.subtract(days=40)
with patch("workbench_timetable.pendulum.now", return_value=now):
    limit = TimeRestriction(old, None, True)
    last = DataInterval.exact(old)
    slots = []
    for _ in range(6):
        run = dag.timetable.next_dagrun_info(last_automated_data_interval=last, restriction=limit)
        slots.append(run.run_after.in_timezone("Asia/Shanghai").format("DD HH:mm"))
        last = run.data_interval
    assert slots == ["09 08:00", "09 21:00", "10 08:00", "10 21:00", "11 08:00", "11 21:00"]

conf = {"day": "2026-11-16", "mode": "outage", "slot": "21:00"}
context = {"dag_run": SimpleNamespace(conf=conf, run_id="test", run_after=now),
           "ti": SimpleNamespace(task_id="catalog", try_number=1)}
assert payload(context) == {**conf, "run_id": "test", "step": "catalog", "attempt": 1}
with patch.dict("os.environ", {"SCHEDULING_FAST_DEMO": "1", "SCHEDULING_DEV": "1"}):
    assert FixedIntervals().evaluate(Exception(), 2, 3, context).retry_delay == timedelta(seconds=10)
# 睡眠前已经落在元库里的一个旧班次，也必须在实际业务请求前跳过。
stale = SimpleNamespace(run_type="scheduled", start_date=now, logical_date=old)
with patch("workbench_daily.get_current_context", return_value={"dag_run": stale}), patch("workbench_daily.post") as send:
    try:
        execute.function()
    except AirflowSkipException:
        pass
    else:
        raise AssertionError("旧班次进入了业务流程")
    send.assert_not_called()
print("通过：七个步骤的顺序、跳过与失败传播、5/10/20 分钟重试、开发快演、上海双班和三日追赶窗口")
