"""共用交易日历和收益口径。行情的公开时刻与收盘成交时刻分别处理。"""

from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import datetime, time, timedelta
from decimal import Decimal
from functools import lru_cache
from typing import NamedTuple
from uuid import uuid4

from backend.catalog.rules import SHANGHAI, TradingCalendar


@lru_cache(maxsize=1)
def trading_days():
    cal = TradingCalendar.load()
    days = []
    day = cal.start
    while day <= cal.end:
        if cal.trading_day(day):
            days.append(day)
        day += timedelta(days=1)
    return tuple(days)


class Bar(NamedTuple):
    close: Decimal
    turnover: Decimal
    industry: str
    index: Decimal


class Market:
    def __init__(self):
        self.bars = defaultdict(dict)
        self.indices = {}

    @staticmethod
    def industry_levels(conn, *, start, end, industries=None):
        levels = {}
        for row in conn.execute(
            """
            SELECT sw_level1_industry,trade_date,min(industry_index_level) AS lo,
                   max(industry_index_level) AS hi FROM pit_daily_market
             WHERE available_at<=app_as_of()
               AND (%s::date IS NULL OR trade_date>=%s)
               AND (%s::date IS NULL OR trade_date<=%s)
               AND (%s::text[] IS NULL OR sw_level1_industry=ANY(%s))
             GROUP BY sw_level1_industry,trade_date
        """,
            (start, start, end, end, industries, industries),
        ):
            levels[row["sw_level1_industry"], row["trade_date"]] = (
                row["lo"] if row["lo"] == row["hi"] else None
            )
        return levels

    @classmethod
    def load(cls, conn, codes=None, *, end=None, start=None, indices=None):
        """只取会话时点前已发布的行情。start/end 按交易日期含首尾。"""
        market = cls()
        filters = ["available_at <= app_as_of()"]
        args = []
        if start is not None:
            filters.append("trade_date >= %s")
            args.append(start)
        if end is not None:
            filters.append("trade_date <= %s")
            args.append(end)
        if codes is not None:
            filters.append("security_code = ANY(%s)")
            args.append(list(codes))

        with conn.cursor(name="bars_" + uuid4().hex) as cursor:
            cursor.execute(
                """SELECT security_code, trade_date, adjusted_close, turnover,
                          sw_level1_industry, industry_index_level
                     FROM pit_daily_market WHERE """
                + " AND ".join(filters),
                args,
            )
            for row in cursor:
                market.add(row)
        if indices is not None:
            market.indices = indices
        elif codes is not None and market.bars:
            # 个股换行业后，取同日其他成员登记的原行业点位。互相冲突的点位按待核实处理。
            industries = {b.industry for series in market.bars.values() for b in series.values()}
            market.indices = cls.industry_levels(
                conn, start=start, end=end, industries=sorted(industries)
            )
        return market

    def add(self, row):
        day = row["trade_date"]
        bar = Bar(
            row["adjusted_close"],
            row["turnover"],
            row["sw_level1_industry"],
            row["industry_index_level"],
        )
        self.bars[row["security_code"]][day] = bar
        key = (bar.industry, day)
        if self.indices.get(key, bar.index) == bar.index:
            self.indices[key] = bar.index
        else:
            self.indices[key] = None

    @staticmethod
    def entry_date(available_at):
        local = available_at.astimezone(SHANGHAI)
        days = trading_days()
        i = (bisect_right if local.time() >= time(15) else bisect_left)(days, local.date())
        if i < len(days) and local.date() >= days[0]:
            return days[i]
        return None

    @staticmethod
    def prior_date(available_at, lag=0):
        local = available_at.astimezone(SHANGHAI)
        days = trading_days()
        # 恰在16:30，收盘价尚不满足严格早于预测时刻。
        i = (bisect_right if local.time() > time(16, 30) else bisect_left)(days, local.date())
        i -= 1 + lag
        return days[i] if i >= 0 else None

    def label(self, code, available_at, horizon, *, industry=None, entry_date=None):
        start = entry_date or self.entry_date(available_at)
        days = trading_days()
        if start is None:
            return None
        i = bisect_left(days, start) + horizon
        if i >= len(days):
            return None
        end = days[i]
        series = self.bars.get(code, {})
        first, last = series.get(start), series.get(end)
        if industry is None:
            previous = series.get(self.prior_date(available_at))
            industry = previous.industry if previous else None
        index_start = self.indices.get((industry, start))
        index_end = self.indices.get((industry, end))
        if not (first and last and first.close > 0 and index_start and index_end):
            return None
        stock = last.close / first.close - 1
        benchmark = index_end / index_start - 1
        return {
            "entry_date": start,
            "exit_date": end,
            "stock_return": stock,
            "industry_return": benchmark,
            "known_at": datetime.combine(end, time(16, 30), SHANGHAI),
            "outcome": int(stock > benchmark),
        }
