"""日行情、历史行业归属及同日行业指数。批处理只追加、逐证券提交。"""

from bisect import bisect_right
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from backend.catalog.rules import security_code

# 申万 2021 版三级行业代码的前两位 -> 一级指数，31 项经成份表逐项对照。
SW_INDEX = {
    "11": "801010",  # 农林牧渔
    "22": "801030",  # 基础化工
    "23": "801040",  # 钢铁
    "24": "801050",  # 有色金属
    "27": "801080",  # 电子
    "28": "801880",  # 汽车
    "33": "801110",  # 家用电器
    "34": "801120",  # 食品饮料
    "35": "801130",  # 纺织服饰
    "36": "801140",  # 轻工制造
    "37": "801150",  # 医药生物
    "41": "801160",  # 公用事业
    "42": "801170",  # 交通运输
    "43": "801180",  # 房地产
    "45": "801200",  # 商贸零售
    "46": "801210",  # 社会服务
    "48": "801780",  # 银行
    "49": "801790",  # 非银金融
    "51": "801230",  # 综合
    "61": "801710",  # 建筑材料
    "62": "801720",  # 建筑装饰
    "63": "801730",  # 电力设备
    "64": "801890",  # 机械设备
    "65": "801740",  # 国防军工
    "71": "801750",  # 计算机
    "72": "801760",  # 传媒
    "73": "801770",  # 通信
    "74": "801950",  # 煤炭
    "75": "801960",  # 石油石化
    "76": "801970",  # 环保
    "77": "801980",  # 美容护理
}
PROVIDER = "sina-hfq/sw2021-v1"


def as_day(value):
    return date.fromisoformat(str(value)[:10])


def number(value, *, positive=False):
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"数据源返回了无效数字 {value!r}") from exc
    if not result.is_finite() or result < 0 or (positive and not result):
        raise ValueError(f"数据源返回了无效数字 {value!r}")
    return result


def changes(rows):
    """保留历史变更的生效日。相同证券同日若有冲突，整批暂停而不任选一条。"""
    grouped = defaultdict(dict)
    for row in rows:
        key = security_code(str(row["symbol"]).zfill(6))
        started = as_day(row["start_date"])
        prefix = str(row["industry_code"])[:2]
        if grouped[key].setdefault(started, prefix) != prefix:
            raise ValueError(f"申万对 {key} 在 {started} 给出了两种行业")
    if not grouped:
        raise ValueError("申万行业变更清单为空")
    return {key: sorted(items.items()) for key, items in grouped.items()}


def effective(history, day):
    # key 仅对历史记录生效，二分查找最后一项“生效日 <= 交易日”。
    i = bisect_right(history, day, key=lambda pair: pair[0])
    return history[i - 1][1] if i else None


def trading_days(calendar, start, end):
    return [start + timedelta(days=i) for i in range((end - start).days + 1)
            if calendar.trading_day(start + timedelta(days=i))]


def join_prices(prices, factors, history, index, days, code):
    """后复权价=原收盘×当日已生效因子；成交额沿用原值。逐项留出缺口。"""
    factors_by_date = {}
    for row in factors:
        day = as_day(row["date"])
        factor = number(row["hfq_factor"], positive=True)
        if factors_by_date.setdefault(day, factor) != factor:
            raise ValueError(f"{day} 后复权因子冲突")
    timeline = sorted(factors_by_date.items())
    daily = {}
    expected = set(days)
    missing = []
    for row in prices:
        day = as_day(row["date"])
        if not days or not days[0] <= day <= days[-1]:
            continue
        if day not in expected or day in daily:
            raise ValueError(f"{code} 在 {day} 出现非交易日或重复行情")
        daily[day] = row
    result = []
    for day in days:
        row = daily.get(day)
        if row is None:
            # 首次纳入行业前可能已交易；到手的原始日线一律保留待核实。
            if history and day >= history[0][0]:
                missing.append((day, "无日线（停牌、退市或来源缺日待核）"))
            continue
        prefix = effective(history, day)
        sector = SW_INDEX.get(prefix)
        factor = effective(timeline, day)
        if sector is None or factor is None:
            missing.append((day, "缺当日行业或后复权因子"))
            continue
        level = index(sector).get(day)
        if level is None:
            missing.append((day, "缺同日行业指数"))
            continue
        close = (number(row["close"], positive=True) * factor).quantize(Decimal(".01"))
        result.append((code, day, close, number(row["amount"]), sector, level))
    return result, missing


def save(conn, code, start, end, rows, complete):
    if not rows:
        return 0
    with conn.cursor() as cursor:
        cursor.executemany(
            """INSERT INTO pit_daily_market
               (security_code,trade_date,adjusted_close,turnover,sw_level1_industry,industry_index_level)
               VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""", rows)
        inserted = cursor.rowcount
    # 重叠区间已有的旧来源值必须也和本次一致，不能用冲突忽略掩盖修订。
    existing = conn.execute(
        """SELECT trade_date, adjusted_close, turnover, sw_level1_industry, industry_index_level
           FROM pit_daily_market WHERE security_code=%s AND trade_date BETWEEN %s AND %s""",
        (code, start, end)).fetchall()
    stored = {item["trade_date"]: (item["adjusted_close"], item["turnover"],
                                   item["sw_level1_industry"], item["industry_index_level"])
              for item in existing}
    for _, day, *values in rows:
        if stored.get(day) != tuple(values):
            raise ValueError(f"{code} {day} 行情与库内记录不同，保留原记录并请核对修订")
    if complete:
        conn.execute(
            """INSERT INTO market_backfill_done (security_code,start_date,end_date,provider,row_count)
               VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
            (code, start, end, PROVIDER, len(rows)))
    return inserted
