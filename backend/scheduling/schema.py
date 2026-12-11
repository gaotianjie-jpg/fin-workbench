"""网页和调度器约定的运行参数。"""

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

Step = Literal["catalog", "pdfs", "parse", "extract", "store", "settle", "reconcile"]
Mode = Literal["archive", "outage", "live"]
Slot = Literal["08:00", "21:00"]
Action = Literal["idempotency", "backup", "restore-drill", "backup-clean"]
LABELS = {"catalog": "抓目录", "pdfs": "下载回购原件", "parse": "解析", "extract": "抽取",
              "store": "入库", "settle": "到期结算", "reconcile": "对账"}


class StepError(RuntimeError):
    """可原样展示给学员的业务错误。"""


class Run(BaseModel):
    day: date
    mode: Mode = "archive"
    slot: Slot = "08:00"


class Attempt(Run):
    step: Step
    attempt: int = Field(ge=1, le=100)
    run_id: str = Field(min_length=1, max_length=250)


class Operation(Run):
    step: Action
    run_id: str
    attempt: int = 1
