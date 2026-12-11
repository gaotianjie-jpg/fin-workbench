"""课前按日期回填，或在每日 16:30 之后补当天收盘。"""

import argparse
import csv
import gzip
import json
import os
import re
import sys
import time
from datetime import date, datetime, timedelta
from datetime import time as clock_time
from functools import cache, lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile

import akshare as ak
import requests
from akshare.exceptions import AkshareException, RateLimitError
from py_mini_racer import JSEvalException

from backend.catalog.rules import SHANGHAI, TradingCalendar
from backend.common import db
from backend.market.service import (
    PROVIDER,
    SW_INDEX,
    as_day,
    changes,
    join_prices,
    number,
    save,
    trading_days,
)
from backend.market.throttle import limited_http

STOCK = re.compile(r"(?:[03]\d{5}\.SZ|6\d{5}\.SH|(?:[48]\d{5}|920\d{3})\.BJ)")
REPORT = Path.home() / ".fin-workbench-data/reports/04/market"


def retry(fetch, **kwargs):
    for attempt in range(3):
        try:
            return fetch(**kwargs)
        except (requests.RequestException, TimeoutError) as exc:
            response = getattr(exc, "response", None)
            if (attempt == 2 or isinstance(exc, RateLimitError)
                    or (response is not None and 400 <= response.status_code < 500)):
                raise
            time.sleep(2 ** (attempt + 1))


def cached_csv(path, fetch):
    if not path.exists():
        frame = retry(fetch)
        if frame.empty:
            raise ValueError(f"{path.stem} 无数据")
        with NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as tmp:
            frame.to_csv(tmp, index=False)
        os.replace(tmp.name, path)
    with path.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def last_close(calendar, moment):
    day = moment.date()
    if moment.time() < clock_time(16, 30):
        day -= timedelta(days=1)
    while not calendar.trading_day(day):
        day -= timedelta(days=1)
    return day


def pending_symbols(codes, start, end):
    with db.connect() as conn:
        done = conn.execute(
            """SELECT security_code FROM market_backfill_done
               WHERE start_date <= %s AND end_date >= %s AND provider=%s""",
            (start, end, PROVIDER)).fetchall()
    return sorted(set(codes) - {row["security_code"] for row in done})


def daily_index_levels(rows, day):
    levels = {}
    for row in rows:
        key = str(row["指数代码"])
        if as_day(row["发布日期"]) != day or key in levels:
            raise ValueError(f"申万 {day} 日分析日期或代码异常")
        levels[key] = number(row["收盘指数"], positive=True)
    return levels


def write_stock_cache(path, data):
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp, gzip.open(
        tmp, "wt", encoding="utf-8"
    ) as stream:
        json.dump(data, stream, ensure_ascii=False)
    os.replace(tmp.name, path)


def stock_data(cache, key, start, end, stamp):
    if cache.exists():
        with gzip.open(cache, "rt", encoding="utf-8") as f:
            data = json.load(f)
        if not data["refresh"] or data["observed"] == stamp:
            return data
    # 直接解码新浪的原始日线，避免因股本未披露漏掉实际成交日。
    price = retry(ak.stock_zh_a_cdr_hist_sina, symbol=key,
                  start_date=start.strftime("%Y%m%d"), end_date=end.strftime("%Y%m%d"))
    if price.empty:
        raise ValueError("范围内无日线，检查上市、停牌或退市日期")
    factor = retry(ak.stock_zh_a_hist_sina, symbol=key, adjust="hfq-factor")
    return {
        "observed": stamp,
        "prices": price[["date", "close", "amount"]].astype(str).to_dict("records"),
        "factors": factor[["date", "hfq_factor"]].astype(str).to_dict("records"),
    }


def run(args, counts):
    now = datetime.now(SHANGHAI)
    calendar = TradingCalendar.load()
    latest = last_close(calendar, now)
    start, end = (latest, latest) if args.daily else (args.start, args.end)
    if not start or not end or start > end or end > latest:
        raise ValueError(f"请输入起止日期，止日须不晚于上海最近已结束的收盘 {latest}")
    days = trading_days(calendar, start, end)
    if not days:
        print("区间内无已收盘交易日")
        return 0
    out = REPORT / f"{start}_{end}"
    out.mkdir(parents=True, exist_ok=True)
    stamp = now.date().isoformat()
    history = changes(cached_csv(REPORT / f"sw_members_{stamp}.csv", ak.stock_industry_clf_hist_sw))

    @cache
    def daily_levels(day):
        compact = day.strftime("%Y%m%d")
        # 所有行业共用一份日分析。上游无记录时，AKShare 1.20.76 抛出 KeyError("发布日期")。
        try:
            rows = cached_csv(REPORT / f"sw_daily_{compact}.csv",
                              lambda: ak.index_analysis_daily_sw(symbol="一级行业", start_date=compact,
                                                                 end_date=compact))
        except KeyError as exc:
            if exc.args != ("发布日期",):
                raise
            return {}
        return daily_index_levels(rows, day)

    @lru_cache(maxsize=len(SW_INDEX))
    def index(sector):
        cached = REPORT / f"sw_{sector}_{stamp}.csv"
        rows = cached_csv(cached, lambda: ak.index_hist_sw(symbol=sector, period="day"))
        items = {}
        for row in rows:
            day = as_day(row["日期"])
            if day < start or day > end:
                continue
            if str(row["代码"]) != sector or day in items:
                raise ValueError(f"{sector} 指数代码或交易日异常")
            items[day] = number(row["收盘"], positive=True)
        if days[-1] not in items:
            # 同日盘中或上游未发布时拿到的指数不可永久视为成功缓存。
            cached.unlink(missing_ok=True)
        for day in days:
            if day not in items and (level := daily_levels(day).get(sector)) is not None:
                items[day] = level
        return items

    if args.symbols:
        symbols = sorted(set(args.symbols.split(",")))
        if not all(STOCK.fullmatch(code) for code in symbols):
            raise ValueError("证券格式例：600000.SH,000001.SZ,920001.BJ")
    else:
        with db.connect() as conn:
            catalog = conn.execute(
                """SELECT DISTINCT security_code FROM raw_announcements
                   WHERE announced_at >= (%s::date::timestamp AT TIME ZONE 'Asia/Shanghai')
                   AND announced_at < ((%s::date+1)::timestamp AT TIME ZONE 'Asia/Shanghai')""",
                (start, end)).fetchall()
        symbols = sorted({k for k, h in history.items() if h[0][0] <= end} |
                         {r["security_code"] for r in catalog if STOCK.fullmatch(r["security_code"] or "")})
    if args.limit:
        symbols = symbols[:args.limit]
    todo = pending_symbols(symbols, start, end)
    skipped = len(symbols) - len(todo)
    print(f"{start} 至 {end}，证券 {len(symbols)}，已完成 {skipped}，待处理 {len(todo)}", flush=True)
    failures = added = connected_failures = 0
    started = time.monotonic()
    log = out / "attempts.jsonl"
    ak.set_timeout((10, 40))
    for code in todo:
        digits, venue = code.split(".")
        key = venue.lower() + digits
        entry = {"证券": code, "登记时刻": datetime.now(SHANGHAI).isoformat()}
        try:
            stock_cache = out / f"{code}.json.gz"
            data = stock_data(stock_cache, key, start, end, stamp)
            rows, missing = join_prices(data["prices"], data["factors"],
                                        history.get(code, []), index, days, code)
            with db.connect() as conn:
                added += save(conn, code, start, end, rows, not missing)
            if not rows or missing:
                entry["待补"] = [{"日期": str(d), "原因": reason} for d, reason in missing]
                failures += 1
                # 缺申万指数的几千只证券共用一个补数入口，不为此重取个股行情。
                # 个股原始返回缺日则次日重新取，以区别停牌与截断。
                data["refresh"] = any("日线" in reason or "因子" in reason for _, reason in missing)
                write_stock_cache(stock_cache, data)
            else:
                stock_cache.unlink(missing_ok=True)
            entry["有效行"] = len(rows)
            connected_failures = 0
        except (ValueError, IndexError, KeyError, SyntaxError, AkshareException, JSEvalException, requests.RequestException) as exc:
            failures += 1
            entry["错误"] = f"{type(exc).__name__}: {exc}"[:500]
            if (isinstance(exc, RateLimitError)
                    or getattr(getattr(exc, "response", None), "status_code", None) == 429):
                entry["限流"] = True
            connected_failures = connected_failures + 1 if isinstance(exc, requests.RequestException) else 0
        with log.open("a", encoding="utf-8") as f:
            print(json.dumps(entry, ensure_ascii=False), file=f)
        print(f"{code} 有效 {entry.get('有效行', 0)} 行，缺日 {len(entry.get('待补', []))}，"
              f"{entry.get('错误', '')}", flush=True)
        if entry.get("限流"):
            print("来源要求限流，本轮结束。冷却后用原命令续跑。")
            break
        if connected_failures >= 3:
            print("连续三只证券网络失败，保留已写入的行情，恢复后原命令续跑。")
            break
    print(f"新增 {added} 行，跳过 {skipped} 只，待核/失败 {failures} 只，"
          f"实际 HTTP {counts['requests']}，历时 {time.monotonic()-started:.1f} 秒。明细 {log}")
    return 1 if failures else 0


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--start", type=date.fromisoformat)
    p.add_argument("--end", type=date.fromisoformat)
    p.add_argument("--daily", action="store_true")
    p.add_argument("--symbols", default="")
    p.add_argument("--limit", type=int)
    args = p.parse_args()
    if args.limit is not None and args.limit < 1:
        p.error("limit 至少为 1")
    with limited_http() as counts:
        return run(args, counts)


if __name__ == "__main__":
    sys.exit(main())
