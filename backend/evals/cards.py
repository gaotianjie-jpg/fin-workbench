"""成绩单：选一版提示词和一条路由，在金标和日常银标上各跑一遍，出四样数——质量、金银差距、速度、成本。

成绩单定格保存（eval_scorecards），前后对比、选型都读它。同一版再点"测基线"时接着用已有的
运行（没跑完的续跑），要重新真跑一遍（量波动）就传 fresh=True。
"""

from psycopg.types.json import Jsonb

from backend.common import db, effects

from . import gold, runner, samples, scoring
from .util import connection, percentile

NOTE_SILVER_BIAS = ("银标是用参考版提示词和主力模型生成的：拿同一版提示词、同一款模型去银标上测会虚高。"
                    "对外效果以金标为准，银标只看前后变化的方向。")


def _group(prompt_version, route, thinking, dict_version=""):
    return f"score:{prompt_version}:{route}:{int(thinking)}" + (f":{dict_version}" if dict_version else "")


def _sequence(prefix, conn):
    row = conn.execute("""
        SELECT max(substring(group_id from '#([0-9]+)$')::int) AS n FROM eval_runs
        WHERE left(group_id, %s) = %s
    """, (len(prefix) + 1, prefix + "#")).fetchone()
    return row["n"] or 0


def _timing(run_ids, conn):
    """几次运行合在一起的费用和延迟。费用只在有费用数据的份上平均，并报出有几份有数据。"""
    rows = conn.execute("""
        SELECT cost_usd, ttft_ms, total_ms, status, model FROM eval_run_items
        WHERE run_id = ANY(%s) AND status IN ('ok', 'failed')
    """, (run_ids,)).fetchall()
    ok = [row for row in rows if row["status"] == "ok"]
    costs = [float(row["cost_usd"]) for row in ok if row["cost_usd"] is not None]
    models = sorted({row["model"] for row in ok if row["model"]})
    return {
        "docs": len(ok), "failed": len(rows) - len(ok),
        "fail_rate": (len(rows) - len(ok)) / len(rows) if rows else None,
        "cost_per_doc_usd": sum(costs) / len(costs) if costs else None, "cost_known": len(costs),
        "cost_total_usd": sum(costs),
        "ttft_ms_p50": percentile([row["ttft_ms"] for row in ok], 0.5),
        "ttft_ms_p95": percentile([row["ttft_ms"] for row in ok], 0.95),
        "total_ms_p50": percentile([row["total_ms"] for row in ok], 0.5),
        "total_ms_p95": percentile([row["total_ms"] for row in ok], 0.95),
        "model": "、".join(models) or None,
    }


def compute(gold_run_id, silver_run_id, c):
    """按现在的金标、银标答案和分级清单，给这两次运行算出成绩单上的全部数字（不存库）。"""
    run = c.execute("SELECT * FROM eval_runs WHERE id = %s", (gold_run_id or silver_run_id,)).fetchone()
    levels = scoring.read_levels(c)
    level_of = {item["key"]: item["level"] for item in levels["items"]}
    gold_answers = gold.answers(c)
    parts = {}
    for name, run_id, answers in (("gold", gold_run_id, gold_answers),
                                  ("silver", silver_run_id, scoring.silver_answers("daily", c))):
        parts[name] = scoring.evaluate(scoring.run_predictions(run_id, c), answers, level_of) \
            if run_id and answers else None
    timing = _timing([i for i in (gold_run_id, silver_run_id) if i], c)
    yearly = scoring.yearly_volume(c)
    progress = gold.summary(c)
    gold_f1 = parts["gold"] and parts["gold"]["overall"]["f1"]
    silver_f1 = parts["silver"] and parts["silver"]["overall"]["f1"]
    counts = {level: sum((parts[name] or {"levels": {}})["levels"].get(level, 0) for name in parts)
              for level in ("fatal", "serious", "minor")}
    docs = sum((parts[name] or {"docs": 0})["docs"] for name in parts)
    return {
        "prompt_version": run["prompt_version"], "route": run["route"], "thinking": run["thinking"],
        "dict_version": run["dict_version"], "model": timing["model"],
        "gold": parts["gold"], "silver": parts["silver"],
        "gap": gold_f1 - silver_f1 if gold_f1 is not None and silver_f1 is not None else None,
        "levels": counts, "weighted": scoring.weighted(counts, docs),
        "levels_version": levels["version"], "timing": timing,
        "yearly_docs": yearly,
        "yearly_cost_usd": timing["cost_per_doc_usd"] * yearly
        if timing["cost_per_doc_usd"] is not None else None,
        "gold_complete": progress["complete"],
        "gold_reviewed": f"{progress['reviewed_cells']}/{progress['total_cells']}",
        "notes": [NOTE_SILVER_BIAS] + ([] if progress["complete"] else [
            (f"金标还没核完（{progress['reviewed_cells']}/{progress['total_cells']} 格），"
             "金标分只算了八格都核过的那几份。")]),
    }


def build(gold_run_id, silver_run_id, *, label="", group_id=None, lesson=None, conn=None):
    """给这两次运行算一张成绩单并存下来。"""
    with connection(conn) as c:
        payload = compute(gold_run_id, silver_run_id, c)
        run = payload
        row = c.execute("""
            INSERT INTO eval_scorecards (group_id, label, prompt_version, route, thinking, dict_version,
                                         gold_run_id, silver_run_id, payload)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id, created_at
        """, (group_id, label, run["prompt_version"], run["route"], run["thinking"], run["dict_version"],
              gold_run_id, silver_run_id, Jsonb(payload))).fetchone()
        if lesson is not None:
            record_effects(payload, lesson, c)
    return {"id": row["id"], "created_at": row["created_at"], "label": label, "group_id": group_id,
            "gold_run_id": gold_run_id, "silver_run_id": silver_run_id, **payload}


def record_effects(card, lesson, conn=None):
    """把成绩单上的数登记进 effect_metrics。"""
    version = f"{card['prompt_version']}/{card['route']}" + ("/开思考" if card["thinking"] else "")
    common = {"version": version, "lesson": lesson, "conn": conn}
    for name, label in (("gold", "金标"), ("silver", "银标")):
        part = card[name]
        if not part or part["overall"]["f1"] is None:
            continue
        for key, metric in (("f1", "F1"), ("precision", "抽得准"), ("recall", "抽得全")):
            if part["overall"][key] is not None:
                effects.record("extract", f"{label} {metric}", round(100 * part["overall"][key], 1),
                               unit="%", sample_size=part["docs"], **common)
    if card["gap"] is not None:
        effects.record("extract", "金标银标 F1 差", round(100 * card["gap"], 1), unit="百分点", **common)
    effects.record("extract", "致命错误条数", card["levels"]["fatal"], unit="条", **common)
    if card["weighted"] is not None:
        effects.record("extract", "加权错误分", card["weighted"], unit="分/百份", **common)
    timing = card["timing"]
    if timing["cost_per_doc_usd"] is not None:
        effects.record("extract", "单份费用", round(timing["cost_per_doc_usd"], 6), unit="美元/份",
                       sample_size=timing["cost_known"], **common)
        effects.record("extract", "全年费用估算", round(card["yearly_cost_usd"], 2), unit="美元/年",
                       note=f"按最近一年 {card['yearly_docs']} 份回购公告", **common)
    for key, metric in (("ttft_ms_p50", "首字延迟中位数"), ("ttft_ms_p95", "首字延迟 95 分位"),
                        ("total_ms_p50", "总耗时中位数"), ("total_ms_p95", "总耗时 95 分位")):
        if timing[key] is not None:
            effects.record("extract", metric, round(timing[key]), unit="毫秒", sample_size=timing["docs"],
                           **common)


def baseline(prompt_version, *, route="buyback", thinking=False, dict_version="", fresh=False,
             concurrency=4, lesson=3, label="", progress=None, sets=("gold", "silver")):
    """一键测基线：金标和日常银标各跑一遍（已有的接着用），出成绩单并登记效果数字。"""
    prefix = _group(prompt_version, route, thinking, dict_version)
    with db.connect() as conn:
        sequence = _sequence(prefix, conn)
        have = {"gold": bool(conn.execute("SELECT 1 FROM eval_set_items WHERE set_name = %s LIMIT 1",
                                          (samples.GOLD,)).fetchone()),
                "silver": bool(conn.execute("SELECT 1 FROM eval_silver WHERE split = 'daily' LIMIT 1").fetchone())}
    sequence = sequence + 1 if fresh or sequence == 0 else sequence
    group_id = f"{prefix}#{sequence}"
    runs, stopped = {}, None
    for name in sets:
        if not have.get(name):
            continue
        summary = runner.run(runner.RunSpec(
            sample_set=name, prompt_version=prompt_version, route=route, thinking=thinking,
            dict_version=dict_version, kind="score", group_id=group_id, label=name, concurrency=concurrency,
        ), progress=progress and (lambda done, total, row, name=name: progress(name, done, total)))
        runs[name] = summary
        stopped = stopped or summary["stop_reason"]
        if stopped:
            break
    if not runs:
        raise ValueError("金标和银标都还没有，请主控先跑 make lesson-03-prepare")
    card = build(runs.get("gold", {}).get("run_id"), runs.get("silver", {}).get("run_id"),
                 label=label or f"第 {sequence} 遍", group_id=group_id, lesson=None if stopped else lesson)
    card["stopped"] = stopped
    return card


CARD = "SELECT id, group_id, label, gold_run_id, silver_run_id, created_at, payload FROM eval_scorecards"


def _flat(row):
    return {**{key: row[key] for key in row if key != "payload"}, **row["payload"]}


def read(card_id, conn=None):
    with connection(conn) as c:
        row = c.execute(CARD + " WHERE id = %s", (card_id,)).fetchone()
    return _flat(row) if row else None


def recent(limit=30, conn=None):
    with connection(conn) as c:
        return [_flat(row) for row in c.execute(CARD + " ORDER BY id DESC LIMIT %s", (limit,))]


def latest(prompt_version, *, route="buyback", thinking=False, count=1, conn=None):
    """这一版最近的几张成绩单，新的在前。同一遍运行重算过多次的只留最新那张。"""
    with connection(conn) as c:
        rows = c.execute("""
            SELECT * FROM (
                SELECT DISTINCT ON (coalesce(group_id, id::text)) id, group_id, label, gold_run_id,
                       silver_run_id, created_at, payload
                FROM eval_scorecards WHERE prompt_version = %s AND route = %s AND thinking = %s
                ORDER BY coalesce(group_id, id::text), id DESC
            ) cards ORDER BY id DESC LIMIT %s
        """, (prompt_version, route, thinking, count)).fetchall()
    return [_flat(row) for row in rows]
