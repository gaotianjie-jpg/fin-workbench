"""第 5 课：错例分类，和改动前后的对比表。

错例分类：一次评测里所有错的格，按"字段 × 哪种错"归类，按条数从多到少排，点开能看到具体公告和原句。
前后对比：两版各自最近一遍的运行，按同一套金标、银标答案和同一版分级清单重新打分，
并排出一张表，变好变坏标出来；"金标涨了银标没涨"这类情形给出提示。表里只有数字，可以贴进合并请求。
"""

from backend.common import db, effects

from . import cards, gold, scoring, silver
from .normalize import FIELD_LABELS
from .util import connection

FATAL_RULE = "致命错误条数只许减、不许增。"


def error_cases(card_id=None, *, conn=None):
    """一张成绩单背后的全部错格（按现在的答案重算），归好类。不给 card_id 就取最新一张。"""
    with connection(conn) as c:
        card = cards.read(card_id, c) if card_id else next(iter(cards.recent(1, c)), None)
        if card is None:
            return {"card": None, "groups": [], "types": [], "levels": {}, "total": 0}
        levels = scoring.level_map(c)
        cases = []
        for name, run_id, answers in (("金标", card["gold_run_id"], gold.answers(c)),
                                      ("银标", card["silver_run_id"], scoring.silver_answers("daily", c))):
            if not run_id or not answers:
                continue
            for error in scoring.score(scoring.run_predictions(run_id, c), answers)["errors"]:
                cases.append({**error, "set": name})
        titles = {row["announcement_id"]: row for row in c.execute("""
            SELECT announcement_id, title, security_name FROM raw_announcements WHERE announcement_id = ANY(%s)
        """, (list({case["announcement_id"] for case in cases}),))}
    groups, types, by_level = {}, {}, {"fatal": 0, "serious": 0, "minor": 0}
    for case in cases:
        kind = scoring.KIND[case["kind"]]
        level = levels.get(case["kind"], kind["default"])
        info = titles.get(case["announcement_id"], {})
        key = (case["field"], case["kind"])
        group = groups.setdefault(key, {
            "key": f"{case['field']}|{case['kind']}", "field": case["field"],
            "label": FIELD_LABELS[case["field"]], "kind": case["kind"], "kind_label": kind["label"],
            "explain": kind["explain"], "type": kind["type"], "level": level,
            "level_label": scoring.LEVEL_LABELS[level], "count": 0, "gold": 0, "silver": 0, "cases": []})
        group["count"] += 1
        group["gold" if case["set"] == "金标" else "silver"] += 1
        group["cases"].append({
            "announcement_id": case["announcement_id"], "title": info.get("title"),
            "security_name": info.get("security_name"), "set": case["set"],
            "answer": case["gold"], "answer_cell": case["gold_cell"],
            "got": case["pred"], "got_cell": case["pred_cell"],
        })
        types[kind["type"]] = types.get(kind["type"], 0) + 1
        if level in by_level:
            by_level[level] += 1
    ordered = sorted(groups.values(), key=lambda g: (-g["count"], scoring.LEVELS.index(g["level"]), g["key"]))
    return {
        "card": {key: card[key] for key in ("id", "prompt_version", "route", "thinking", "model", "created_at",
                                             "gold_run_id", "silver_run_id")},
        "groups": ordered, "total": len(cases), "levels": by_level,
        "types": [{"type": name, "count": types.get(name, 0)} for name in scoring.TYPES if types.get(name)],
    }


# （行的名字，怎么从成绩单里取数，越大越好还是越小越好，显示的写法）
def _f1(name):
    return lambda card: card[name] and card[name]["overall"]["f1"]


ROWS = (
    ("金标 F1", _f1("gold"), "higher", "percent"),
    ("银标 F1", _f1("silver"), "higher", "percent"),
    ("致命错误条数", lambda card: card["levels"]["fatal"], "lower", "count"),
    ("严重错误条数", lambda card: card["levels"]["serious"], "lower", "count"),
    ("一般错误条数", lambda card: card["levels"]["minor"], "lower", "count"),
    ("加权错误分（每百份）", lambda card: card["weighted"], "lower", "number"),
    ("单份费用（美元）", lambda card: card["timing"]["cost_per_doc_usd"], "lower", "usd"),
    ("首字延迟中位数（毫秒）", lambda card: card["timing"]["ttft_ms_p50"], "lower", "ms"),
    ("总耗时中位数（毫秒）", lambda card: card["timing"]["total_ms_p50"], "lower", "ms"),
    ("金标整份核对通过率", lambda card: card["gold"] and card["gold"]["verify_rate"], "higher", "percent"),
)


def shown(value, style):
    if value is None:
        return "—"
    if style == "percent":
        return f"{100 * value:.1f}%"
    if style == "usd":
        return f"{value:.5f}"
    if style == "count":
        return str(int(value))
    return f"{value:.0f}" if style == "ms" else f"{value:g}"


def shown_delta(delta, style):
    if delta is None:
        return "—"
    if style == "percent":
        return f"{100 * delta:+.1f} 个百分点"
    if style == "usd":
        return f"{delta:+.5f}"
    if style == "count":
        return f"{int(delta):+d}"
    return f"{delta:+.0f}" if style == "ms" else f"{delta:+g}"


def _fresh(card, conn):
    """按现在的答案和分级清单把这张成绩单背后的运行重算一遍，保证两版用的是同一把尺子。"""
    return {**card, **cards.compute(card["gold_run_id"], card["silver_run_id"], conn)}


def compare(base_version, new_version, *, route="buyback", new_route=None, thinking=False, new_thinking=None,
            conn=None):
    """两版的前后对比。哪一版还没测过，missing 里会说，rows 为空。"""
    new_route = new_route or route
    new_thinking = thinking if new_thinking is None else new_thinking
    with connection(conn) as c:
        base_cards = cards.latest(base_version, route=route, thinking=thinking, count=2, conn=c)
        new_cards = cards.latest(new_version, route=new_route, thinking=new_thinking, count=1, conn=c)
        if (base_version, route, thinking) == (new_version, new_route, new_thinking):
            new_cards, base_cards = base_cards[:1], base_cards[1:]  # 同一版和自己比：最新一遍对上一遍
        missing = [label for label, found in ((f"{base_version}/{route}", base_cards),
                                              (f"{new_version}/{new_route}", new_cards)) if not found]
        if missing:
            return {"missing": missing, "rows": [], "flags": [], "kinds": [], "markdown": ""}
        base, new = _fresh(base_cards[0], c), _fresh(new_cards[0], c)
        rerun = _fresh(base_cards[1], c) if len(base_cards) > 1 else None
        views = {(view["prompt_version"], view["route"], view["thinking"]): view
                 for view in silver.holdout_views(c)}
    noise = None
    other = rerun or (new if (base_version, route, thinking) == (new_version, new_route, new_thinking) else None)
    if other and _f1("gold")(base) is not None and _f1("gold")(other) is not None:
        noise = abs(_f1("gold")(base) - _f1("gold")(other))  # 同一版两遍之间差多少
    rows = []
    for name, pick, better, style in ROWS:
        before, after, again = pick(base), pick(new), rerun and pick(rerun)
        delta = after - before if before is not None and after is not None else None
        verdict = "—" if delta is None else "持平" if delta == 0 else \
            "变好" if (delta > 0) == (better == "higher") else "变坏"
        rows.append({"name": name, "base": before, "rerun": again, "new": after, "delta": delta,
                     "verdict": verdict, "style": style, "base_text": shown(before, style),
                     "rerun_text": shown(again, style), "new_text": shown(after, style),
                     "delta_text": shown_delta(delta, style)})
    by_name = {row["name"]: row for row in rows}
    gold_delta, silver_delta = by_name["金标 F1"]["delta"], by_name["银标 F1"]["delta"]
    flags = []
    fatal = by_name["致命错误条数"]["delta"]
    if fatal and fatal > 0:
        flags.append({"tone": "bad", "text": f"致命错误多了 {int(fatal)} 条。{FATAL_RULE}F1 涨再多也先别合。"})
    if gold_delta is not None and noise is not None and rerun and abs(gold_delta) <= noise:
        flags.append({"tone": "warn", "text": f"金标 F1 的变化（{shown_delta(gold_delta, 'percent')}）没有超出"
                      f"同一版跑两遍的波动（{100 * noise:.1f} 个百分点），不算进步也不算退步。"})
    if gold_delta is not None and silver_delta is not None and gold_delta > 0 and silver_delta <= 0:
        text = "金标涨了，银标没涨：可能在往那 20 份金标上硬凑。" if silver_delta == 0 else \
            "金标涨了，银标反而掉了：先逐格查银标掉分的格，是银标自己错了、新版改对了，还是新版在金标上硬凑。"
        flags.append({"tone": "warn", "text": text})
    cost = by_name["单份费用（美元）"]
    if cost["delta"] and cost["base"] and cost["delta"] / cost["base"] > 0.2:
        flags.append({"tone": "warn", "text": f"单份费用涨了 {100 * cost['delta'] / cost['base']:.0f}%，超过 20%。"})
    if not flags and gold_delta is not None and gold_delta > 0:
        flags.append({"tone": "good", "text": "金标、银标没有反向，致命错误没有增加。"})
    kinds = []
    for key, kind in scoring.KIND.items():
        counts = [sum((card[name] or {"kinds": {}})["kinds"].get(key, 0) for name in ("gold", "silver"))
                  for card in (base, new)]
        if any(counts):
            kinds.append({"kind": key, "label": kind["label"], "type": kind["type"], "base": counts[0],
                          "new": counts[1], "delta": counts[1] - counts[0]})
    kinds.sort(key=lambda item: (-abs(item["delta"]), -item["base"]))
    holdout = [{"label": label, "view": views.get(key)} for label, key in (
        (f"{base_version}/{route}", (base_version, route, thinking)),
        (f"{new_version}/{new_route}", (new_version, new_route, new_thinking)))]
    result = {
        "missing": [], "base": _brief(base), "new": _brief(new), "rerun": rerun and _brief(rerun),
        "noise": noise, "rows": rows, "flags": flags, "kinds": kinds, "holdout": holdout,
    }
    result["markdown"] = markdown(result)
    return result


def _brief(card):
    return {"id": card["id"], "prompt_version": card["prompt_version"], "route": card["route"],
            "thinking": card["thinking"], "model": card["model"], "created_at": card["created_at"],
            "gold_docs": card["gold"] and card["gold"]["docs"], "silver_docs": card["silver"] and card["silver"]["docs"],
            "gold_cells": card["gold"] and (card["gold"]["overall"]["tp"] + card["gold"]["overall"]["fn"]),
            "levels_version": card["levels_version"]}


def _name(card):
    return f"{card['prompt_version']} / {card['route']}" + ("（开思考）" if card["thinking"] else "")


def markdown(result):
    """对比表的 Markdown 写法，贴进合并请求用。只有数字，没有公告原文。"""
    base, new, rerun = result["base"], result["new"], result["rerun"]
    mark = {"变好": "变好", "变坏": "**变坏**", "持平": "持平", "—": "—"}
    lines = [f"### 评测前后对比：{_name(base)} → {_name(new)}", "",
             (f"考题：金标 {new['gold_docs'] or 0} 份、日常银标 {new['silver_docs'] or 0} 份；"
             f"错误分级清单第 {new['levels_version']} 版。两版按同一套答案打分。"), ""]
    head = ["指标", f"改之前（{base['prompt_version']}）"] + ([f"{base['prompt_version']} 另一遍"] if rerun else []) \
        + [f"改之后（{new['prompt_version']}）", "变化", ""]
    lines += ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for row in result["rows"]:
        cells = [row["name"], row["base_text"]] + ([row["rerun_text"]] if rerun else []) \
            + [row["new_text"], row["delta_text"], mark[row["verdict"]]]
        lines.append("| " + " | ".join(cells) + " |")
    if result["noise"] is not None:
        lines += ["", f"同一版跑两遍，金标 F1 相差 {100 * result['noise']:.1f} 个百分点；分差比它小的不算数。"]
    if base["gold_cells"]:
        lines.append(f"金标一共 {base['gold_cells']} 个有值的格，一格约合 {100 / base['gold_cells']:.1f} 个百分点。")
    if result["flags"]:
        lines += ["", "**提示**", *[f"- {flag['text']}" for flag in result["flags"]]]
    changed = [item for item in result["kinds"] if item["delta"]][:8]
    if changed:
        lines += ["", "各种错的条数变化（金标加银标）：", "", "| 哪种错 | 改之前 | 改之后 | 变化 |", "|---|---|---|---|"]
        lines += [f"| {item['label']} | {item['base']} | {item['new']} | {item['delta']:+d} |" for item in changed]
    seen = [item for item in result["holdout"] if item["view"]]
    if seen:
        lines += ["", "留出那份银标（每版只看一次）："] + [
            f"- {item['label']}：F1 {100 * item['view']['scores']['overall']['f1']:.1f}%"
            f"（{item['view']['scores']['docs']} 份）" for item in seen
            if item["view"]["scores"]["overall"]["f1"] is not None]
    return "\n".join(lines) + "\n"


def run_compare(base_version, new_version, *, route="buyback", thinking=False, rerun_base=False,
                concurrency=4, lesson=5, progress=None):
    """把两版都测到（测过的不重跑；rerun_base 时把改之前那版再真跑一遍量波动），然后出对比。"""
    def stage(label):
        return progress and (lambda name, done, total: progress(f"{label} {name}", done, total))

    stopped = []
    plan = [(base_version, False, f"{base_version}"), (new_version, False, f"{new_version}")]
    if rerun_base:
        with db.connect() as conn:
            have = len(cards.latest(base_version, route=route, thinking=thinking, count=2, conn=conn))
        if have < 2:
            plan.insert(1, (base_version, have >= 1, f"{base_version} 再跑一遍"))
    for version, fresh, label in plan:
        card = cards.baseline(version, route=route, thinking=thinking, fresh=fresh, concurrency=concurrency,
                              lesson=None, progress=stage(label))
        if card["stopped"]:
            stopped.append(f"{label}：{card['stopped']}")
    result = compare(base_version, new_version, route=route, thinking=thinking)
    result["stopped"] = "；".join(stopped) or None
    if not stopped and result["rows"] and lesson is not None:
        with db.connect() as conn:
            record_effects(result, lesson, conn)
    return result


def record_effects(result, lesson, conn=None):
    """登记第 5 课的数：改前改后的金标、银标 F1，致命错误条数，单份费用和耗时。"""
    names = {"金标 F1": ("金标 F1", "%", 100), "银标 F1": ("银标 F1", "%", 100),
             "致命错误条数": ("致命错误条数", "条", 1), "单份费用（美元）": ("单份费用", "美元/份", 1),
             "总耗时中位数（毫秒）": ("总耗时中位数", "毫秒", 1)}
    for side, tag in (("base", "改之前"), ("new", "改之后")):
        card = result[side]
        version = f"{card['prompt_version']}/{card['route']}"
        for row in result["rows"]:
            if row["name"] in names and row[side] is not None:
                metric, unit, scale = names[row["name"]]
                effects.record("extract", metric, round(row[side] * scale, 6 if unit == "美元/份" else 1),
                               unit=unit, version=version, lesson=lesson, note=tag, conn=conn)
