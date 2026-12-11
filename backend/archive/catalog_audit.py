"""读取既有目录审计和本机采集器的单日补抓日志，供第九课演示。"""

import argparse
import re
from pathlib import Path

from backend.archive.api import overview
from backend.common import db

FINISHED = re.compile(r"^(\d{4}-\d\d-\d\d) 登记 \d+ 个编号.*核对并写审计")
GAP = re.compile(r"^(\S+) (sh|sz|bj) 应有 (\d+) 条，实有 (\d+) 条，差额 (-?\d+) 条，已记审计$")
SUMMARY = re.compile(r"^本段有差额 (\d+) 天，各板块绝对差额合计 (\d+) 条$")


def single_day_rechecks(lines):
    day = None
    finished = 0
    gaps = {}
    result = {}
    for line in lines:
        line = line.strip()
        if match := FINISHED.match(line):
            day = match[1]
            finished += 1
            gaps = {}
        elif match := GAP.fullmatch(line):
            if match[1] == day:
                expected, actual, signed = map(int, match.groups()[2:])
                if signed != expected - actual:
                    raise ValueError(f"{day} 的板块差额与两边原数不符")
                gaps[match[2]] = signed
        elif match := SUMMARY.fullmatch(line):
            if finished == 1:
                total = sum(map(abs, gaps.values()))
                if (int(bool(total)), total) != tuple(map(int, match.groups())):
                    raise ValueError(f"{day} 的逐板块记录与收尾汇总不符")
                result[day] = gaps
            day, finished, gaps = None, 0, {}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log", type=Path, default=Path.home() / ".fin-workbench-data/regap.log")
    path = parser.parse_args().log
    with db.session() as conn:
        audit = overview(conn, 0)["audit"]
    if audit["days"]:
        print(
            f"库内三板块齐全 {audit['days']} 天，有差额 {audit['different']} 天，净差额 {audit['net_gap']} 条。"
        )
    else:
        print("本库尚无三板块齐全的目录审计。")
    if path.exists():
        with path.open(encoding="utf-8") as f:
            records = single_day_rechecks(f)
        absolute = sum(abs(n) for gaps in records.values() for n in gaps.values())
        net = sum(sum(x.values()) for x in records.values())
        print(
            f"单日补抓日志共 {len(records)} 天，{sum(any(x.values()) for x in records.values())} 天有差额，"
            f"绝对差额 {absolute} 条，净差额 {net:+} 条。"
        )
        for day, gaps in sorted(records.items()):
            print(
                day,
                ", ".join(f"{plate} {gap:+}" for plate, gap in gaps.items())
                or "三个板块差额均为零",
            )


if __name__ == "__main__":
    main()
