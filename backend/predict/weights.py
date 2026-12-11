"""按同时有三路预测、已揭晓的相同样本算误差，再做每周有界调权。"""

import math
from bisect import bisect_left, bisect_right
from datetime import timedelta

from psycopg.types.json import Jsonb

from backend.catalog.rules import SHANGHAI
from backend.predict.live import CUTOFF, current_only
from backend.predict.market import trading_days

NAMES = {"lr": "逻辑回归", "llm": "大模型判断", "base": "历史平均"}
INITIAL = dict.fromkeys(NAMES, 1 / 3)
ETA = 1.0
STEP = 0.1
FLOOR = 0.05
CEILING = 0.85
WINDOW = 60
HALF_LIFE = 20


def allocation(old, losses):
    """先算指数加权，再等比例分配；到上下界的路线固定，其余继续按比例分。"""
    raw = {k: old[k] * math.exp(-ETA * losses[k]) for k in NAMES}
    total = sum(raw.values())
    low = {k: max(FLOOR, old[k] - STEP) for k in NAMES}
    high = {k: min(CEILING, old[k] + STEP) for k in NAMES}

    def bounded(k, scale):
        return min(high[k], max(low[k], raw[k] * scale))

    left, right = 0.0, max(high[k] / raw[k] for k in NAMES)
    for _ in range(64):
        scale = (left + right) / 2
        if sum(bounded(k, scale) for k in NAMES) < 1:
            left = scale
        else:
            right = scale
    return [
        {
            "route": k,
            "label": NAMES[k],
            "old": old[k],
            "loss": losses[k],
            "raw": raw[k],
            "normalized": raw[k] / total,
            "low": low[k],
            "high": high[k],
            "new": bounded(k, right),
            "change": bounded(k, right) - old[k],
        }
        for k in NAMES
    ]


def _saved(conn, horizon):
    return conn.execute(
        f"""
        SELECT id,created_at,routes FROM predict_weight_updates
        WHERE horizon_days=%s AND source='live' AND created_at<={CUTOFF}
        ORDER BY id DESC LIMIT 1
    """,
        (horizon,),
    ).fetchone()


def active_weights(conn, horizon):
    prior = _saved(conn, horizon)
    return {r["route"]: r["new"] for r in prior["routes"]} if prior else INITIAL.copy()


def _week(day):
    return day - timedelta(days=day.weekday())


def _replay(conn, horizon, batch):
    # 名单、标签、逻辑回归和历史平均均取批次建立时的同一轮回放。
    return conn.execute(
        f"""
        WITH manifest AS (
            SELECT config FROM predict_runs WHERE kind='memory_sample' AND label=%s
              AND created_at<={CUTOFF} ORDER BY id LIMIT 1)
        SELECT p.probability AS lr,p.base_probability AS base,j.judgment AS llm,p.outcome,
               p.entry_date,p.horizon_days
        FROM manifest m
        JOIN predict_runs r ON r.id=(m.config->>'replay_run_id')::bigint
          AND r.kind='replay' AND r.config->>'pool'=m.config->'settings'->>'pool'
          AND r.config->>'feature_set'=m.config->'settings'->>'feature_set' AND r.created_at<={CUTOFF}
        JOIN predict_replay_predictions p ON p.run_id=r.id AND p.segment='tune'
        JOIN predict_llm_judgments j USING (announcement_id,horizon_days)
        WHERE j.repeat=1 AND j.variant='masked' AND j.judgment IS NOT NULL
          AND j.outcome=p.outcome AND j.batch=%s AND j.created_at<={CUTOFF} AND j.available_at<={CUTOFF}
          AND p.available_at<={CUTOFF} AND p.horizon_days=%s
        ORDER BY p.entry_date,p.announcement_id
        """,
        (batch,batch,horizon),
    ).fetchall()


def calculate(rows, horizon, source, old, day):
    days = trading_days()
    end = bisect_right(days, day) - 1
    first = max(0, end - WINDOW + 1)
    samples = []
    weekly = {}
    for r in rows:
        if not r.get("day"):
            # 历史回放使用结算端点日，不把结果提前记到公告日。
            pos = bisect_left(days, r["entry_date"]) + horizon
            if pos >= len(days):
                continue
            due = days[pos]
        else:
            due = r["day"]
        if due > day or due < days[first]:
            continue
        age = end - (bisect_right(days, due) - 1)
        weight = 2 ** (-age / HALF_LIFE)
        p = {k: float(r[k]) for k in NAMES}
        y = r["outcome"]
        samples.append((weight, {k: (p[k] - y) ** 2 for k in NAMES}))
        if r.get("weights"):
            snapshot = r["weights"]
            dynamic = snapshot.get("weighted_probability")
            if dynamic is None:
                dynamic = sum(p[k] * snapshot[k] for k in NAMES)
            fixed_probability = snapshot.get("fixed_probability", sum(p.values()) / len(p))
            signed = (dynamic - y) ** 2
            fixed = (fixed_probability - y) ** 2
            weekly.setdefault(_week(due), []).append(signed - fixed)
    mass = sum(w for w, _ in samples)
    losses = {k: sum(w * errors[k] for w, errors in samples) / mass for k in NAMES} if mass else {}
    routes = allocation(old, losses) if mass else []
    prior_weeks = [_week(day) - timedelta(weeks=n) for n in (1, 2, 3, 4)]
    frozen = all(w in weekly and sum(weekly[w]) > 0 for w in prior_weeks)
    if frozen:
        for r in routes:
            r.update(new=old[r["route"]], change=0)
    return {
        "source": source,
        "horizon": horizon,
        "sample_size": len(samples),
        "eta": ETA,
        "window": WINDOW,
        "half_life": HALF_LIFE,
        "floor": FLOOR,
        "ceiling": CEILING,
        "max_step": STEP,
        "as_of_date": day,
        "frozen": frozen,
        "routes": routes,
        "weekly_comparison": [
            {"week": w, "n": len(errors), "difference": sum(errors) / len(errors)}
            for w, errors in sorted(weekly.items())
        ],
    }


def view(conn, horizon=20, *, batch="memory-v1"):
    old = active_weights(conn, horizon)
    day = conn.execute("SELECT (app_as_of() AT TIME ZONE 'Asia/Shanghai')::date AS day").fetchone()[
        "day"
    ]
    rows = conn.execute(
        f"""
        SELECT l.probability AS lr,i.llm_probability AS llm,i.base_probability AS base,s.outcome,
               (s.settled_at AT TIME ZONE 'Asia/Shanghai')::date AS day,i.weights
        FROM predict_live_inputs i JOIN prediction_signal_ledger l ON i.ledger_id=l.id
        JOIN prediction_settlements s ON s.ledger_id=l.id
        WHERE l.horizon_days=%s AND l.registered_at<={CUTOFF} AND s.settled_at<={CUTOFF}
          AND i.llm_probability IS NOT NULL ORDER BY s.settled_at,l.id
    """,
        (horizon,),
    ).fetchall()
    result = calculate(rows, horizon, "live", old, day)
    if result["sample_size"]:
        saved = _saved(conn, horizon)
        if saved and _week(saved["created_at"].astimezone(SHANGHAI).date()) == _week(day):
            result.update(
                routes=saved["routes"],
                saved_id=saved["id"],
                saved=True,
                sample_size=saved["routes"][0]["sample_size"],
                frozen=saved["routes"][0]["frozen"],
            )
        return result
    history = _replay(conn, horizon, batch)
    if history:
        days = trading_days()
        dates = [
            days[i] for r in history
            if (i := bisect_left(days, r["entry_date"]) + horizon) < len(days) and days[i] <= day
        ]
        if dates:
            source = "demo" if batch.startswith("demo") else "replay"
            return calculate(history, horizon, source, INITIAL, max(dates))
    return result


def update(conn, horizon=20):
    current_only(conn)
    conn.execute("SELECT pg_advisory_xact_lock(74691, 108)")
    result = view(conn, horizon)
    if not result["routes"] or result["source"] != "live" or result.get("saved"):
        return result
    for route in result["routes"]:
        route.update(sample_size=result["sample_size"], frozen=result["frozen"])
    row = conn.execute(
        """
        INSERT INTO predict_weight_updates(horizon_days,source,eta,max_step,floor,ceiling,routes)
        VALUES (%s,'live',%s,%s,%s,%s,%s) RETURNING id
    """,
        (horizon, ETA, STEP, FLOOR, CEILING, Jsonb(result["routes"])),
    ).fetchone()
    return {**result, "saved": True, "saved_id": row["id"]}
