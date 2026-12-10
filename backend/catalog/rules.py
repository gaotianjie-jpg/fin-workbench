"""公告目录的证券标记和上海交易时钟。"""

import json
import os
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

SHANGHAI = ZoneInfo("Asia/Shanghai")
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def security_code(code: str) -> str:
    """给已识别的六位证券代码加交易所后缀，其余来源代码保留原样。"""
    if not re.fullmatch(r"[0-9]{6}", code):
        return code
    if code[0] in "03":
        return code + ".SZ"
    if code[0] == "6":
        return code + ".SH"
    if code[0] in "48" or code.startswith("920"):
        return code + ".BJ"
    # B 股：900 开头在上交所，200 开头在深交所。巨潮的目录里混有 B 股公告。
    if code.startswith("900"):
        return code + ".SH"
    if code.startswith("200"):
        return code + ".SZ"
    return code


def announced_time(milliseconds: int) -> datetime:
    if type(milliseconds) is not int:
        raise ValueError("公告时间须为整型毫秒时间戳")
    return (EPOCH + timedelta(milliseconds=milliseconds)).astimezone(SHANGHAI)


MIDNIGHT_BEFORE_OPEN = frozenset({"SH", "SZ"})


@dataclass(frozen=True)
class TradingCalendar:
    start: date
    end: date
    weekend: frozenset[int]
    holidays: frozenset[date]

    @classmethod
    def load(cls, path: Path | None = None) -> "TradingCalendar":
        path = path or Path(os.getenv("TRADING_CALENDAR_FILE") or Path(__file__).with_name("calendar.json"))
        config = json.loads(path.read_text(encoding="utf-8"))
        start, end = (date.fromisoformat(config[key]) for key in ("start", "end"))
        weekend = frozenset(config["weekend"])
        holidays = frozenset(date.fromisoformat(day) for day in config["holidays"])
        if start > end or not weekend < frozenset(range(1, 8)):
            raise ValueError("交易日历的日期范围或周末规则无效")
        if any(day < start or day > end for day in holidays):
            raise ValueError("节假日超出交易日历覆盖范围")
        return cls(start, end, weekend, holidays)

    def trading_day(self, day: date) -> bool:
        if not self.start <= day <= self.end:
            raise ValueError(f"交易日历未覆盖 {day}，请补齐日历后重试")
        return day.isoweekday() not in self.weekend and day not in self.holidays


def available_at(announced_at: datetime, calendar: TradingCalendar,
                 exchange: str | None = None) -> datetime:
    """公告几点起算"能用"。exchange 取 SH、SZ、BJ，未知时按最保守的算。"""
    if announced_at.tzinfo is None or announced_at.utcoffset() is None:
        raise ValueError("挂网时间必须带时区")
    local = announced_at.astimezone(SHANGHAI)
    day = local.date()
    if calendar.trading_day(day):
        if time.min < local.time() <= time(15):
            return datetime.combine(day, time(15), SHANGHAI)
        # 上海零点其实是"只有日期、没有时刻"。实测沪深标着某日零点的公告，当日凌晨已经挂网，
        # 所以记当日开盘前可用；北交所没有同样的实测依据，仍顺延到下一交易日。
        if local.time() == time.min and exchange in MIDNIGHT_BEFORE_OPEN:
            return datetime.combine(day, time(9, 15), SHANGHAI)
    day += timedelta(days=1)
    while not calendar.trading_day(day):
        day += timedelta(days=1)
    return datetime.combine(day, time(9, 15), SHANGHAI)
