"""每个请求的岗位、回放时点和追踪编号，作为 FastAPI 依赖项注入。"""

import re
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import Depends, Header, HTTPException, Request

from .db import DEFAULT_ROLE, ROLES

SHANGHAI = ZoneInfo("Asia/Shanghai")
CLOSE = time(15, 0)
ROLE_HEADER = "X-Workbench-Role"
AS_OF_HEADER = "X-Workbench-As-Of"
TRACE_HEADER = "X-Request-ID"
TRACE_ID = re.compile(r"[0-9a-f]{32}")


@dataclass(frozen=True)
class RequestContext:
    role: str
    as_of: datetime | None  # None 表示现在，不回放
    trace_id: str

    @property
    def replaying(self):
        return self.as_of is not None


def parse_as_of(text):
    """只给日期 D，含义是 D 当天 15:00（上海）收盘时能知道的；给时刻必须带时区。"""
    text = (text or "").strip()
    if not text:
        return None
    try:
        if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
            return datetime.combine(date.fromisoformat(text), CLOSE, SHANGHAI)
        moment = datetime.fromisoformat(text)
    except ValueError:
        raise ValueError("回放时点须为 YYYY-MM-DD 或带时区的 ISO 时刻") from None
    if moment.utcoffset() is None:
        raise ValueError("回放时刻必须带时区，例如 2025-03-04T15:00:00+08:00")
    return moment


def request_context(
    request: Request,
    x_workbench_role: Annotated[str | None, Header()] = None,
    x_workbench_as_of: Annotated[str | None, Header()] = None,
) -> RequestContext:
    role = (x_workbench_role or "").strip() or DEFAULT_ROLE
    if role not in ROLES:
        raise HTTPException(400, f"未知岗位 {role}，可选 {'、'.join(ROLES)}")
    try:
        as_of = parse_as_of(x_workbench_as_of)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return RequestContext(role, as_of, request.state.trace_id)


# 接口里这样用：def handler(ctx: Context): ...
Context = Annotated[RequestContext, Depends(request_context)]
