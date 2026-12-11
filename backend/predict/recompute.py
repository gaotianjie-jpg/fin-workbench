"""从历史回放的逐笔预测与两侧收益重新算成绩，对照保存值。仅访问验证段。"""

import math

from backend.predict import backtest, model


def replay(conn, pool, feature_set):
    board = backtest.dashboard(conn, pool, feature_set)
    if not board["split"] or not board["replay"]:
        raise ValueError("这个样本池还没有可复算的验证成绩")
    result = []
    for stored in board["replay"]:
        horizon = stored["horizon"]
        config = backtest._config(board["split"], pool, feature_set, horizon)
        run = backtest._run(conn, "replay", config)
        rows = conn.execute(
            """
            SELECT p.probability, p.base_probability, p.outcome,
                   (p.stock_return > p.industry_return)::int AS label
            FROM predict_replay_predictions p JOIN predict_runs r ON p.run_id=r.id
            WHERE p.run_id=%s AND p.segment='tune' AND p.available_at <= app_as_of()
              AND (NOT app_is_replay() OR r.created_at <= app_as_of())
            ORDER BY p.available_at,p.announcement_id
        """,
            (run["id"],),
        ).fetchall()
        obs = [r["label"] for r in rows]
        different = sum(r["outcome"] != r["label"] for r in rows)
        match = different == 0 and stored["n"] == len(rows)
        scores = {}
        for key, col in (("model", "probability"), ("base", "base_probability")):
            fresh = model.scores(obs, [r[col] for r in rows])
            scores[key] = {k: fresh[k] for k in ("brier", "ece")}
            match &= all(
                fresh[k] is not None and stored[key][k] is not None
                and math.isclose(fresh[k], stored[key][k], abs_tol=1e-12) for k in ("brier", "ece")
            )
        result.append(
            {
                "horizon": horizon,
                "n": len(rows),
                "outcome_mismatches": different,
                **scores,
                "ok": match,
            }
        )
    return {
        "pool": pool,
        "features": feature_set,
        "scores": result,
        "ok": all(row["ok"] for row in result),
    }
