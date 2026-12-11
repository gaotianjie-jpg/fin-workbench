"""用评测运行器准备增强版特征。按公告编号抽样，开发段与验证段分别定额。"""

from hashlib import sha256

from backend.common import db
from backend.evals import runner
from backend.extraction import dictionary
from backend.predict import backtest

PURPOSE = "predict_extract"
QUOTAS = (("train", 10), ("tune", 8))


def sample_ids(conn, split):
    samples = backtest._samples(conn, split, "all", "title", 20)
    originals = {
        row["announcement_id"]
        for row in conn.execute(
            """SELECT announcement_id FROM raw_announcements
               WHERE announcement_id=ANY(%s) AND local_path IS NOT NULL AND sha256 IS NOT NULL
                 AND NOT code_needs_review""",
            ([row["announcement_id"] for row in samples],),
        )
    }
    ids = []
    for segment, limit in QUOTAS:
        candidates = [row["announcement_id"] for row in samples
                      if row["segment"] == segment and row["announcement_id"] in originals]
        candidates.sort(key=lambda key: sha256(("predict06-ref-v1/" + key).encode()).digest())
        if not candidates:
            raise ValueError(f"{segment} 段缺少有原件和完整20日行情的回购公告")
        ids.extend(candidates[:limit])
    return ids


def prepare(*, version, route, dict_version=None, dry_run=False):
    chosen = dictionary.get(dict_version) if dict_version else dictionary.for_prompt(version)
    with db.session() as conn:
        split = backtest._split(conn, "all", "title")
        if not split:
            raise ValueError("请先用 make lesson-11-prepare 装载时间切分")
        group = f"predict-extract-v1/{split['id']}"
        label = f"{version}/{route}/{chosen.version}"
        # 同一批的并行启动和重试共享已落库的清单，避免重复调用网关。
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 106))", (group + "/" + label,))
        run_id = runner.find_run(group, label)
        if run_id is None:
            ids = sample_ids(conn, split)
        else:
            ids = [row["announcement_id"] for row in conn.execute(
                "SELECT announcement_id FROM eval_run_items WHERE run_id=%s ORDER BY announcement_id", (run_id,)
            )]
        if dry_run:
            return {"run_id": run_id, "ids": ids, "dictionary_version": chosen.version}
        if run_id is None:
            run_id = runner.create_run(runner.RunSpec(
                sample_set="预测课开发段和验证段", ids=ids, prompt_version=version,
                route=route, dict_version=chosen.version, temperature=0, concurrency=2, save=True,
                group_id=group, label=label, purpose=PURPOSE,
            ))
        result = runner.execute(run_id)
        if result["status"] != "finished" or result["failed"] or result["unavailable"]:
            raise ValueError(f"抽取运行 {run_id} 未完成：{result['stop_reason'] or '详见逐份结果'}")
        # 相同提示词和模型重跑时，事件表会复用旧行；只计入与本次字典一致的事件。
        stored = conn.execute(
            """SELECT count(*) AS n FROM eval_run_items i WHERE i.run_id=%s AND i.verified
                 AND EXISTS (SELECT 1 FROM fn_buyback_events_as_of(app_as_of()) e
                             LEFT JOIN buyback_event_dictionary d ON d.event_id=e.id
                             WHERE e.announcement_id=i.announcement_id AND e.model=i.model
                               AND e.prompt_version=%s AND coalesce(d.dictionary_version,%s)=%s)""",
            (run_id, version, dictionary.BASE, chosen.version),
        ).fetchone()["n"]
        return {"run_id": run_id, "total": result["total"], "verified": result["verified"], "stored": stored,
                "dictionary_version": chosen.version, "cost_known": result["cost_known"],
                "known_cost_usd": result["cost_total"] if result["cost_known"] else None}
