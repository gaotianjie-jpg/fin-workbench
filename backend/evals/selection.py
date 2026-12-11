"""第 6 课：选型对比。勾几个候选，同一版提示词、同一批考题，金标各跑 N 遍（看分数稳不稳），
银标各跑一遍，出一张表：效果、稳定性、成本、延迟、失败率，再按学员给的权重排个序。

候选是"路由 + 开不开思考"（见 config.CANDIDATES）。每一遍都是可续跑的批量运行，
同样参数的选型上次没跑完，再调一次接着跑，不重复花钱。
"""

from psycopg.types.json import Jsonb

from backend.common import db, effects

from . import config, gold, runner, scoring
from .cards import _timing
from .util import connection

DEFAULT_WEIGHTS = {"effect": 50, "cost": 20, "latency": 10, "stability": 20}
WEIGHT_LABELS = {"effect": "效果（金标 F1）", "cost": "成本（单份费用）", "latency": "延迟（单份总耗时）",
                 "stability": "稳定性（几遍之间的最大差）"}
SILVER_NOTE = "※ 这一款参与了银标出题，银标分偏高，只作参考，不和别的候选比。"


def _spread(values):
    values = [value for value in values if value is not None]
    return max(values) - min(values) if len(values) > 1 else None


def _mean(values):
    values = [value for value in values if value is not None]
    return sum(values) / len(values) if values else None


def _find_same(params, conn, *, finished):
    """同样参数的上一次选型：没跑完的（接着跑）或跑完的（直接用）。"""
    row = conn.execute("""
        SELECT id FROM eval_selections WHERE (status = 'finished') = %s AND params = %s ORDER BY id DESC LIMIT 1
    """, (finished, Jsonb(params))).fetchone()
    return row and row["id"]


def run_selection(prompt_version, *, candidates=None, runs=3, silver_limit=50, concurrency=4, lesson=6,
                  fresh=False, progress=None):
    """让每个候选在金标上跑 runs 遍、在银标（前 silver_limit 份，0 表示不跑）上跑一遍，出对比。

    同样参数的选型：上次没跑完就接着跑；跑完过就不再调模型，只按现在的答案重新算一遍。
    fresh=True 才从头真跑一次新的。
    """
    keys = list(candidates or config.CANDIDATE)
    for key in keys:
        if key not in config.CANDIDATE:
            raise ValueError(f"没有这个候选：{key}。可选 {'、'.join(config.CANDIDATE)}")
    params = {"prompt_version": prompt_version, "candidates": keys, "runs": runs, "silver_limit": silver_limit}
    with db.connect() as conn:
        selection_id = _find_same(params, conn, finished=False)
        if selection_id is None and not fresh:
            selection_id = _find_same(params, conn, finished=True)
        if selection_id is None:
            selection_id = conn.execute(
                "INSERT INTO eval_selections (prompt_version, params) VALUES (%s, %s) RETURNING id",
                (prompt_version, Jsonb(params))).fetchone()["id"]
        silver_ids = runner.resolve_sample("silver", conn)[:silver_limit] if silver_limit else []
    group, stopped = f"selection:{selection_id}", None
    for key in keys:
        candidate = config.CANDIDATE[key]
        plan = [(f"{key}#{index}", "gold", None, f"金标第 {index} 遍") for index in range(1, runs + 1)]
        if silver_ids:
            plan.append((f"{key}#silver", f"selection-{selection_id}-silver", silver_ids, "银标"))
        for label, sample, ids, stage in plan:
            summary = runner.run(runner.RunSpec(
                sample_set=sample, ids=ids or [], prompt_version=prompt_version, route=candidate["route"],
                thinking=candidate["thinking"], kind="selection", group_id=group, label=label,
                concurrency=concurrency,
            ), progress=progress and (lambda done, total, row, stage=stage, name=candidate["label"]:
                                      progress(f"{name} {stage}", done, total)))
            stopped = stopped or summary["stop_reason"]
            if stopped:
                break
        if stopped:
            break
    with db.connect() as conn:
        result = build(selection_id, conn)
        conn.execute("UPDATE eval_selections SET result = %s, status = %s, finished_at = clock_timestamp() WHERE id = %s",
                     (Jsonb(result), "stopped" if stopped else "finished", selection_id))
        if not stopped and lesson is not None:
            record_effects(result, lesson, conn)
        return {**read(selection_id, conn), "stopped": stopped}


def build(selection_id, conn):
    """按现在的答案把这次选型的每个候选算一行。"""
    selection = conn.execute("SELECT * FROM eval_selections WHERE id = %s", (selection_id,)).fetchone()
    runs = conn.execute("SELECT id, label FROM eval_runs WHERE group_id = %s ORDER BY id",
                        (f"selection:{selection_id}",)).fetchall()
    levels = scoring.level_map(conn)
    gold_answers, silver_answers = gold.answers(conn), scoring.silver_answers("daily", conn)
    yearly = scoring.yearly_volume(conn)
    rows = []
    for key in selection["params"]["candidates"]:
        candidate = config.CANDIDATE[key]
        mine = {run["label"].split("#", 1)[1]: run["id"] for run in runs if run["label"].startswith(f"{key}#")}
        gold_runs = [mine[index] for index in sorted(k for k in mine if k.isdigit())]
        scored = [scoring.evaluate(scoring.run_predictions(run_id, conn), gold_answers, levels)
                  for run_id in gold_runs] if gold_answers else []
        f1s = [part["overall"]["f1"] for part in scored]
        silver_part = scoring.evaluate(scoring.run_predictions(mine["silver"], conn), silver_answers, levels) \
            if "silver" in mine and silver_answers else None
        timing = _timing([*gold_runs, *([mine["silver"]] if "silver" in mine else [])], conn)
        rows.append({
            "key": key, "label": candidate["label"], "route": candidate["route"],
            "thinking": candidate["thinking"], "family": candidate["family"],
            "silver_author": candidate["silver_author"], "model": timing["model"],
            "gold_f1": _mean(f1s), "gold_f1_runs": f1s, "spread": _spread(f1s), "runs_done": len(gold_runs),
            "gold_docs": scored[0]["docs"] if scored else 0,
            "silver_f1": silver_part and silver_part["overall"]["f1"],
            "silver_docs": silver_part["docs"] if silver_part else 0,
            "fatal": max((part["levels"]["fatal"] for part in scored), default=None),
            "fatal_silver": silver_part and silver_part["levels"]["fatal"],
            "verify_rate": _mean([part["verify_rate"] for part in scored]),
            "cost_per_doc_usd": timing["cost_per_doc_usd"], "cost_known": timing["cost_known"],
            "docs": timing["docs"], "fail_rate": timing["fail_rate"],
            "ttft_ms_p50": timing["ttft_ms_p50"], "ttft_ms_p95": timing["ttft_ms_p95"],
            "total_ms_p50": timing["total_ms_p50"], "total_ms_p95": timing["total_ms_p95"],
            "yearly_cost_usd": timing["cost_per_doc_usd"] * yearly if timing["cost_per_doc_usd"] is not None else None,
        })
    return {"rows": rows, "yearly_docs": yearly, "runs": selection["params"]["runs"],
            "prompt_version": selection["prompt_version"]}


def rank(rows, weights=None):
    """按权重给候选排序。每一项先在候选之间拉成 0 到 1（最好的 1，最差的 0），再按权重加起来。

    金标上有致命错误的不过门槛，排在最后；数字不全的（没跑完）不参加排序。
    """
    weights = {**DEFAULT_WEIGHTS, **(weights or {})}
    total = sum(max(0, value) for value in weights.values()) or 1
    dims = (("effect", "gold_f1", True), ("cost", "cost_per_doc_usd", False),
            ("latency", "total_ms_p50", False), ("stability", "spread", False))
    usable = [row for row in rows
              if all(row[field] is not None for field in ("gold_f1", "cost_per_doc_usd", "total_ms_p50"))]
    ranked = []
    for row in usable:
        parts = {}
        for name, field, higher in dims:
            values = [other[field] for other in usable if other[field] is not None]
            value = row[field]
            if value is None or not values:
                parts[name] = None
                continue
            low, high = min(values), max(values)
            parts[name] = 1.0 if high == low else ((value - low) / (high - low) if higher
                                                   else (high - value) / (high - low))
        score = sum(max(0, weights[name]) * (parts[name] if parts[name] is not None else 0.5)
                    for name, _f, _u in dims) / total
        ranked.append({"key": row["key"], "label": row["label"], "score": round(100 * score, 1), "parts": parts,
                       "passed": not row["fatal"]})
    ranked.sort(key=lambda item: (not item["passed"], -item["score"]))
    for index, item in enumerate(ranked, 1):
        item["rank"] = index
    return {"weights": weights, "ranking": ranked,
            "skipped": [row["label"] for row in rows if row not in usable]}


def _percent(value):
    return "—" if value is None else f"{100 * value:.1f}%"


def markdown(found, ranking):
    """选型评估表的 Markdown 写法（课表"交出什么"那张）。只有数字。"""
    result = found["result"]
    lines = [f"### 模型选型评估表：回购公告抽取（提示词 {result['prompt_version']}）", "",
             f"金标每款跑 {result['runs']} 遍取平均；全部经同一个网关、同一把密钥。费用是网关记账的美元数。", "",
             ("| 模型 | 金标 F1（均值） | 几遍最大差 | 银标 F1 | 致命错误条数 | 原句核对通过率 | 单份费用（美元） "
             "| 首字延迟 中位 / 95 分位（秒） | 单份总耗时（秒） | 失败率 |"), "|" + "---|" * 10]
    for row in result["rows"]:
        seconds = [None if row[key] is None else f"{row[key] / 1000:.1f}"
                   for key in ("ttft_ms_p50", "ttft_ms_p95", "total_ms_p50")]
        spread = "—" if row["spread"] is None else f"{100 * row['spread']:.1f} 个百分点"
        lines.append(
            f"| {row['label']} | {_percent(row['gold_f1'])} | {spread} "
            f"| {_percent(row['silver_f1'])}{'※' if row['silver_author'] and row['silver_f1'] is not None else ''} "
            f"| {'—' if row['fatal'] is None else row['fatal']} | {_percent(row['verify_rate'])} "
            f"| {'—' if row['cost_per_doc_usd'] is None else f'{row['cost_per_doc_usd']:.5f}'} "
            f"| {seconds[0] or '—'} / {seconds[1] or '—'} | {seconds[2] or '—'} | {_percent(row['fail_rate'])} |")
    lines += ["", SILVER_NOTE, ""]
    weights = ranking["weights"]
    lines.append("按权重排序（" + "、".join(f"{WEIGHT_LABELS[key].split('（')[0]} {weights[key]}" for key in DEFAULT_WEIGHTS)
                 + "；金标上有致命错误的不过门槛，排最后）：")
    lines += ["", "| 名次 | 模型 | 综合分 | 过没过门槛 |", "|---|---|---|---|"]
    lines += [f"| {item['rank']} | {item['label']} | {item['score']} | {'过' if item['passed'] else '没过（有致命错误）'} |"
              for item in ranking["ranking"]]
    lines += ["", f"一年的账（按最近一年 {result['yearly_docs']} 份回购公告）："]
    lines += [f"- {row['label']}：约 {row['yearly_cost_usd']:.2f} 美元" for row in result["rows"]
              if row["yearly_cost_usd"] is not None]
    return "\n".join(lines) + "\n"


def read(selection_id=None, conn=None, weights=None):
    """读一次选型的结果，带上按权重的排序和 Markdown。不给编号取最近跑完（或重新算过）的那一次。"""
    with connection(conn) as c:
        row = c.execute("SELECT * FROM eval_selections WHERE id = %s", (selection_id,)).fetchone() if selection_id \
            else c.execute("SELECT * FROM eval_selections "
                           "ORDER BY coalesce(finished_at, created_at) DESC, id DESC LIMIT 1").fetchone()
    if row is None:
        return None
    found = {"selection_id": row["id"], "status": row["status"], "created_at": row["created_at"],
             "finished_at": row["finished_at"], "params": row["params"], "result": row["result"]}
    if row["result"]:
        found["ranking"] = rank(row["result"]["rows"], weights)
        found["markdown"] = markdown(found, found["ranking"])
    return found


def record_effects(result, lesson, conn=None):
    """登记第 6 课的数：各模型的金标 F1、几遍之间的最大差、单份费用、首字延迟。"""
    for row in result["rows"]:
        common = {"version": f"{result['prompt_version']}/{row['key']}", "lesson": lesson, "conn": conn}
        if row["gold_f1"] is not None:
            effects.record("extract", "选型：金标 F1", round(100 * row["gold_f1"], 1), unit="%",
                           sample_size=row["gold_docs"], note=f"{row['runs_done']} 遍均值", **common)
        if row["spread"] is not None:
            effects.record("extract", "选型：几遍之间 F1 最大差", round(100 * row["spread"], 1), unit="百分点",
                           sample_size=row["runs_done"], **common)
        if row["cost_per_doc_usd"] is not None:
            effects.record("extract", "选型：单份费用", round(row["cost_per_doc_usd"], 6), unit="美元/份",
                           sample_size=row["cost_known"], **common)
        if row["ttft_ms_p50"] is not None:
            effects.record("extract", "选型：首字延迟中位数", round(row["ttft_ms_p50"]), unit="毫秒",
                           sample_size=row["docs"], **common)
