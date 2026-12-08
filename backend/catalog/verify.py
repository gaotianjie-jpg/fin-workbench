"""比较上海自然日内的本地公告编号数与巨潮三个板块的目录总数。"""

from collections.abc import Iterable, Iterator
from datetime import date, timedelta

from .source import PLATES, query_total


def date_range(start: date, end: date) -> Iterator[date]:
    if start > end:
        raise ValueError("开始日期不能晚于结束日期")
    for offset in range((end - start).days + 1):
        yield start + timedelta(days=offset)


def verify_days(days: Iterable[date], source, store) -> int:
    checked = mismatches = 0
    for day in days:
        totals = {plate: query_total(source.fetch(day, 1, plate=plate)) for plate in PLATES}
        expected = sum(totals.values())
        counts = store.counts_by_plate(day)
        actual = sum(counts.values())
        different = [p for p in PLATES if totals[p] != counts.get(p, 0)]
        checked += 1
        if not different and actual == expected:
            continue
        mismatches += 1
        detail = "，".join(f"{p} {totals[p]}/{counts.get(p, 0)}" for p in PLATES)
        print(f"{day} 接口 {expected}，库内 {actual}，差额（接口减库内）{expected - actual:+d}。"
              f"各板块接口/库内：{detail}；库内板块待定 {counts.get(None, 0)}。")
        if any(totals[p] > counts.get(p, 0) for p in different):
            print(f"补抓：make ingest-catalog START={day} END={day} PDF=none")
    print(f"已核对 {checked} 天，其中 {mismatches} 天数量不一致。")
    return mismatches
