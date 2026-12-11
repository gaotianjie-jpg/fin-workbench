"""上海时间每日两班，自动补最近三个自然日，更早的日期仍可手工触发。"""

from typing import ClassVar

import pendulum
from airflow.plugins_manager import AirflowPlugin
from airflow.timetables.base import TimeRestriction
from airflow.timetables.trigger import CronTriggerTimetable


class WorkbenchTimetable(CronTriggerTimetable):
    def __init__(self):
        super().__init__("0 8,21 * * *", timezone="Asia/Shanghai")

    def serialize(self):
        return {}

    @classmethod
    def deserialize(cls, data):
        return cls()

    def next_dagrun_info(self, *, last_automated_data_interval, restriction):
        floor = pendulum.now("Asia/Shanghai").start_of("day").subtract(days=2)
        if last_automated_data_interval and last_automated_data_interval.end < floor:
            last_automated_data_interval = None
        earliest = max(floor, restriction.earliest) if restriction.earliest else floor
        return super().next_dagrun_info(
            last_automated_data_interval=last_automated_data_interval,
            restriction=TimeRestriction(earliest, restriction.latest, restriction.catchup),
        )


class WorkbenchPlugin(AirflowPlugin):
    name = "workbench_schedule"
    timetables: ClassVar = [WorkbenchTimetable]
