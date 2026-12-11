"""十问按题汇总，多次打回累加费用和服务耗时；缺失费用的题目单列。"""

from collections import defaultdict
from decimal import Decimal

from fastapi import HTTPException

from backend.common import effects

from .quiz import Q, items
from .service import public_turn, run_rows


def summarize(rows):
    by_no = defaultdict(list)
    for row in rows:
        by_no[row["quiz_no"]].append(row)
    completed = correct = first = revised = found = 0
    durations, costs = [], []
    for attempts in by_no.values():
        attempts.sort(key=lambda a: a["attempt"])
        found += int(any((a["grade"] or {}).get("found", False) for a in attempts))
        last = attempts[-1]
        if last["decided"] != "confirm":
            continue
        completed += 1
        passed = last["grade"]["answer_ok"] and last["grade"]["card_ok"]
        correct += passed
        first += passed and last["attempt"] == 1
        revised += passed and last["attempt"] > 1
        durations.append(sum(a["total_ms"] + (a["exec_ms"] or 0) for a in attempts))
        charges = [Decimal(str(a["cost_usd"])) for a in attempts if a["cost_usd"] is not None]
        if len(charges) == len(attempts) and all(charge.is_finite() for charge in charges):
            costs.append(sum(charges))
    return {
        "completed": completed,
        "correct": correct,
        "first_correct": first,
        "revised_correct": revised,
        "rate": (100 * correct / completed) if completed else None,
        "found": found,
        "planted": sum(q.trap is not None for q in Q),
        "avg_ms": sum(durations) / completed if completed else None,
        "max_ms": max(durations, default=None),
        # 效果表接受到小数点后十二位，有三题等非整除的有效分母时也能登记。
        "avg_cost_usd": round(sum(costs) / len(costs), 12) if costs else None,
        "cost_known": len(costs),
    }


def report(conn, ctx, run, *, record=False):
    rows = run_rows(conn, run, ctx)
    summary = summarize(rows)
    if record:
        if summary["completed"] != len(Q):
            raise HTTPException(409, "请完成十问的确认后再登记整轮指标")
        values = [
            ("答案和口径都对的比例", "rate", "%"),
            ("找到的预埋口径错误", "found", "个"),
            ("每问平均响应时间", "avg_ms", "毫秒"),
            ("最慢响应时间", "max_ms", "毫秒"),
            ("每问平均费用", "avg_cost_usd", "美元/问"),
            ("费用完整题数", "cost_known", "题"),
        ]
        for name, key, unit in values:
            count = summary["cost_known"] if key == "avg_cost_usd" else summary["completed"]
            if summary[key] is not None:
                effects.record(
                    "qa",
                    name,
                    summary[key],
                    unit=unit,
                    version=run,
                    lesson=7,
                    sample_size=count,
                    note=f"费用完整 {summary['cost_known']}/10；埋错 {summary['planted']} 个",
                    conn=conn,
                )
    return {"items": items(), "summary": summary, "turns": [public_turn(r) for r in rows]}


def formatted_rows(rows):
    labels = {
        "answer": "答案",
        "group_name": "分组",
        "missing": "金额未披露",
        "missing_dates": "首次预案日未知",
    }
    return (
        "；".join(
            "，".join(
                f"{labels.get(key, key)} {value if value is not None else '未披露'}"
                for key, value in r.items()
            )
            for r in rows
        )
        or "没有符合条件的分组"
    )


def export_report(data, run):
    s = data["summary"]
    lines = [
        "# 回购事件智能问数验收单",
        "",
        f"本轮编号 {run}",
        "",
        f"确认 {s['completed']}/10 题，答案和口径均正确 {s['correct']} 题。首次确认就对 {s['first_correct']} 题，打回后改对 {s['revised_correct']} 题。",
        f"定位预埋错误 {s['found']}/{s['planted']} 个（打回并选中相应口径项）。",
        f"每问平均响应 {s['avg_ms']} 毫秒，最慢 {s['max_ms']} 毫秒（题内累计课堂制卡、缓存读取及执行核对时间，不含课前生成与人工审阅）。"
        if s["completed"]
        else "尚无已确认题目。",
        f"平均费用 {s['avg_cost_usd']} 美元/问。" if s["cost_known"] else "平均费用暂不可算。",
        f"费用完整 {s['cost_known']}/{s['completed']} 题。",
    ]
    for item in items():
        lines.extend(["", f"## 第 {item['no']} 题　{item['text']}", ""])
        turns = [t for t in data["turns"] if t["quiz_no"] == item["no"]]
        if not turns:
            lines.append("待提问。")
        for turn in turns:
            lines.append(
                f"第 {turn['attempt']} 版，{turn['source']}，模型 {turn['model'] or '未记录'}。"
            )
            if prep := turn.get("preparation"):
                fee = prep["cost_usd"] if prep["cost_usd"] is not None else "未知"
                lines.append(
                    f"课前模型耗时 {prep['total_ms']} 毫秒，费用 {fee} 美元。此次课堂复用费用 0 美元。"
                )
            for key, label in [
                ("sample", "样本"),
                ("cutoff", "时点"),
                ("dedup", "去重"),
                ("nulls", "空值"),
            ]:
                lines.append(f"- {label}　{turn['card'][key]}")
            d = turn["decision"]
            if not d:
                lines.append("待审口径。")
            elif d["decision"] == "reject":
                lines.append(f"打回意见　{d['comment']}")
            else:
                lines.append("确认后的答案　" + formatted_rows(d["rows"]))
                lines.append("标准答案　" + formatted_rows(d["grade"]["expected_rows"]))
                lines.append(
                    "答案和口径均正确。"
                    if all(d["grade"][k] for k in ("answer_ok", "card_ok"))
                    else "本次答案或口径与标准不符。"
                )
    return {"filename": f"第07课-问数验收单-{run[:8]}.md", "markdown": "\n".join(lines) + "\n"}
