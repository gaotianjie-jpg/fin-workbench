"""银标：两家模型各自独立抽一遍，程序核对都全过，并且逐字段一致的公告才算数。

生成是一批一批往下抽的：主力先抽一批，核对全过的再交给第二家（核对没过的反正进不了银标，
不花第二家的钱）；数一数一致的有几份，不够就接着抽下一批，直到凑够或候选池用完。
两次运行都可续跑，中断了再调一次 generate 接着来。

银标随机分成两份：日常那份平时打分、可以看错例；留出那份只在打版本号前看一次分数。
"""

import hashlib
import math
import random

from psycopg.types.json import Jsonb

from backend.buyback import FIELDS
from backend.common import db, effects

from . import runner, samples, scoring
from .gold import strip_cells
from .normalize import FIELD_LABELS, normalize_all, same
from .util import connection

GROUP = "silver"
HOLDOUT_SHARE = 0.25


class SilverError(Exception):
    def __init__(self, status_code, detail):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def in_holdout(announcement_id, seed, share=HOLDOUT_SHARE):
    """按公告编号和种子的散列决定进不进留出那份：同一个种子，同一份公告永远分到同一边。"""
    # 候选池是按 md5(编号 + 种子) 排的序，这里得换一种拼法，否则排在前面的会全落进留出那份。
    digest = hashlib.md5(f"holdout:{seed}:{announcement_id}".encode()).hexdigest()
    return int(digest[:8], 16) / 0x100000000 < share


def agreement(main_id, second_id, conn=None):
    """对比两次运行，返回一致的公告、各环节份数、两家都过了核对但不一致时各字段不一致的次数。"""
    query = "SELECT announcement_id, status, verified, evidence FROM eval_run_items WHERE run_id = %s"
    with connection(conn) as c:
        main = {row["announcement_id"]: row for row in c.execute(query, (main_id,))} if main_id else {}
        second = {row["announcement_id"]: row for row in c.execute(query, (second_id,))} if second_id else {}
    sent = [row for row in main.values() if row["status"] in ("ok", "failed")]
    main_verified = [row for row in sent if row["status"] == "ok" and row["verified"]]
    both, agreed, differs = 0, {}, dict.fromkeys(FIELDS, 0)
    for row in main_verified:
        other = second.get(row["announcement_id"])
        if not other or other["status"] != "ok" or not other["verified"]:
            continue
        both += 1
        mine, theirs = normalize_all(row["evidence"]), normalize_all(other["evidence"])
        different = [name for name in FIELDS if not same(mine[name], theirs[name])]
        for name in different:
            differs[name] += 1
        if not different:
            agreed[row["announcement_id"]] = strip_cells(row["evidence"], positions=True)
    second_done = sum(row["status"] in ("ok", "failed") for row in second.values())
    return {
        "agreed": agreed, "sent": len(sent), "main_verified": len(main_verified),
        "second_sent": second_done, "both_verified": both, "agreed_count": len(agreed),
        "pass_rate": len(agreed) / len(sent) if sent else None,
        "differs": [{"field": name, "label": FIELD_LABELS[name], "count": count}
                    for name, count in differs.items()],
        "pending": sorted(set(main) - {row["announcement_id"] for row in sent}),
    }


def _ensure_run(label, route, prompt_version, concurrency, ids, dict_version=""):
    run_id = runner.find_run(GROUP, label)
    if run_id is None:
        return runner.create_run(runner.RunSpec(
            sample_set=samples.POOL, prompt_version=prompt_version, route=route, ids=ids,
            dict_version=dict_version, kind="silver", group_id=GROUP, label=label, concurrency=concurrency))
    runner.add_items(run_id, ids)
    return run_id


def generate(*, target=200, main_route="buyback", second_route="buyback-deepseek", prompt_version="ref",
             dict_version="", concurrency=4, max_candidates=None, seed=samples.DEFAULT_SEED, progress=None):
    """抽到有 target 份银标为止（或候选池、上限用完）。返回 stats()。

    dict_version 是字段字典版本，不给就用这版提示词配的那一版；要和金标预填用的是同一版。
    """
    with db.connect() as conn:
        pool = runner.resolve_sample(samples.POOL, conn)
    limit = min(len(pool), max_candidates or len(pool))
    main_id, second_id = runner.find_run(GROUP, "main"), runner.find_run(GROUP, "second")
    stopped = None
    while True:
        state = agreement(main_id, second_id)
        with db.connect() as conn:
            queued = {row["announcement_id"] for row in conn.execute(
                "SELECT announcement_id FROM eval_run_items WHERE run_id = %s", (main_id,))} if main_id else set()
        unfinished = bool(state["pending"]) or state["main_verified"] > state["second_sent"]
        if state["agreed_count"] >= target and not unfinished:
            break
        fresh = []
        if state["agreed_count"] < target and len(queued) < limit:
            rate = state["pass_rate"] if state["sent"] >= 20 and state["pass_rate"] else 0.4
            need = math.ceil((target - state["agreed_count"]) / max(rate, 0.05) * 1.1)
            room = limit - len(queued)
            fresh = [i for i in pool if i not in queued][:max(1, min(need, 300, room))]
        if not fresh and not unfinished:
            break
        main_id = _ensure_run("main", main_route, prompt_version, concurrency, fresh, dict_version)
        first = runner.execute(main_id, progress=progress and (lambda done, total, row: progress("主力", done, total)))
        with db.connect() as conn:
            verified = [row["announcement_id"] for row in conn.execute(
                "SELECT announcement_id FROM eval_run_items WHERE run_id = %s AND status = 'ok' AND verified",
                (main_id,))]
        second_id = _ensure_run("second", second_route, prompt_version, concurrency, verified, dict_version)
        second = runner.execute(second_id, progress=progress and (lambda done, total, row: progress("第二家", done, total)))
        stopped = first["stop_reason"] or second["stop_reason"]
        if stopped or first["failed"] or second["failed"]:
            # 有没抽成的：把手头一致的先落库，剩下的留给下一次调用续跑，免得在这里空转。
            stopped = stopped or "有抽取失败的份，再跑一次本命令续上"
            break
    state = agreement(main_id, second_id)
    with db.connect() as conn:
        for announcement_id, cells in state["agreed"].items():
            conn.execute("""
                INSERT INTO eval_silver (announcement_id, split, fields, run_main, run_second)
                VALUES (%s, %s, %s, %s, %s) ON CONFLICT (announcement_id) DO NOTHING
            """, (announcement_id, "holdout" if in_holdout(announcement_id, seed) else "daily",
                  Jsonb(cells), main_id, second_id))
        result = stats(conn)
        conn.execute("UPDATE eval_sets SET params = params || %s WHERE name = %s",
                     (Jsonb({"silver": {key: result[key] for key in (
                         "sent", "main_verified", "both_verified", "agreed_count", "pass_rate")},
                         "main_route": main_route, "second_route": second_route,
                         "prompt_version": prompt_version}), samples.POOL))
        if result["sent"]:
            common = {"lesson": 3, "version": f"{prompt_version}/{main_route}+{second_route}", "conn": conn}
            effects.record("extract", "银标份数", result["silver_total"], unit="份",
                           sample_size=result["sent"], **common)
            effects.record("extract", "银标送抽份数", result["sent"], unit="份", **common)
            effects.record("extract", "银标通过率", round(100 * (result["pass_rate"] or 0), 1), unit="%",
                           sample_size=result["sent"], **common)
    return {**result, "stopped": stopped}


def stats(conn=None):
    """银标的来历：送抽多少、各环节剩多少、通过率、日常和留出各几份、哪些字段最常不一致。"""
    with connection(conn) as c:
        runs = {row["label"]: row for row in c.execute(
            "SELECT DISTINCT ON (label) * FROM eval_runs WHERE group_id = %s ORDER BY label, id DESC", (GROUP,))}
        main, second = runs.get("main"), runs.get("second")
        state = agreement(main and main["id"], second and second["id"], c)
        splits = {row["split"]: row["n"] for row in c.execute(
            "SELECT split, count(*) AS n FROM eval_silver GROUP BY split")}
        strata_rows = c.execute("""
            SELECT i.stratum, count(*) AS n FROM eval_silver s
            JOIN eval_set_items i ON i.set_name = %s AND i.announcement_id = s.announcement_id
            GROUP BY 1 ORDER BY 2 DESC
        """, (samples.POOL,)).fetchall()
        pool = c.execute("SELECT count(*) AS n FROM eval_set_items WHERE set_name = %s",
                         (samples.POOL,)).fetchone()["n"]
        cost = c.execute("""
            SELECT coalesce(sum(cost_usd), 0) AS total, count(cost_usd) AS known,
                   count(*) FILTER (WHERE status = 'ok') AS calls
            FROM eval_run_items WHERE run_id = ANY(%s)
        """, ([run["id"] for run in (main, second) if run],)).fetchone()
    state.pop("agreed")
    state["pending"] = len(state["pending"])
    return {
        **state, "pool": pool, "daily": splits.get("daily", 0), "holdout": splits.get("holdout", 0),
        "silver_total": sum(splits.values()), "strata": strata_rows, "cost_usd": cost["total"],
        "cost_known": cost["known"], "cost_calls": cost["calls"],
        "main_route": main and main["route"], "second_route": second and second["route"],
        "prompt_version": main and main["prompt_version"],
        "main_run": main and main["id"], "second_run": second and second["id"],
    }


# ---- 抽检 ----

def new_spot_batch(*, size=10, seed=None, conn=None):
    """从日常那份银标里随机抽 size 份给学员核对。"""
    seed = seed if seed is not None else random.randrange(1, 2**31 - 1)
    with connection(conn) as c:
        ids = [row["announcement_id"] for row in c.execute(
            "SELECT announcement_id FROM eval_silver WHERE split = 'daily' ORDER BY announcement_id")]
        if not ids:
            raise SilverError(409, "还没有银标，请主控先跑 make lesson-03-prepare")
        picked = random.Random(seed).sample(ids, min(size, len(ids)))
        row = c.execute("""
            INSERT INTO eval_spot_batches (kind, seed, announcement_ids) VALUES ('silver', %s, %s)
            RETURNING id
        """, (seed, Jsonb(picked))).fetchone()
    return spot_summary(row["id"], conn)


def latest_spot_batch(conn=None):
    with connection(conn) as c:
        row = c.execute("SELECT id FROM eval_spot_batches WHERE kind = 'silver' ORDER BY id DESC LIMIT 1").fetchone()
    return spot_summary(row["id"], conn) if row else None


def _verdicts(c, batch_id):
    rows = c.execute("""
        SELECT DISTINCT ON (announcement_id, field) announcement_id, field, verdict, note, created_at
        FROM eval_silver_checks WHERE batch_id = %s ORDER BY announcement_id, field, id DESC
    """, (batch_id,)).fetchall()
    result = {}
    for row in rows:
        result.setdefault(row["announcement_id"], {})[row["field"]] = row
    return result


def spot_summary(batch_id, conn=None):
    """抽检进度和错误率。错误率 = 有错的份数 ÷ 八格都看过的份数。"""
    with connection(conn) as c:
        batch = c.execute("SELECT * FROM eval_spot_batches WHERE id = %s", (batch_id,)).fetchone()
        if batch is None:
            raise SilverError(404, "没有这一批抽检")
        verdicts = _verdicts(c, batch_id)
        info = {row["announcement_id"]: row for row in c.execute("""
            SELECT announcement_id, title, security_code, security_name FROM raw_announcements
            WHERE announcement_id = ANY(%s)
        """, (batch["announcement_ids"],))}
    docs = []
    for announcement_id in batch["announcement_ids"]:
        judged = verdicts.get(announcement_id, {})
        wrong = [name for name in FIELDS if name in judged and judged[name]["verdict"] == "wrong"]
        docs.append({**info.get(announcement_id, {"announcement_id": announcement_id}),
                     "judged": len(judged), "done": len(judged) == len(FIELDS),
                     "wrong_fields": [FIELD_LABELS[name] for name in wrong], "wrong": len(wrong)})
    done = [doc for doc in docs if doc["done"]]
    bad = sum(doc["wrong"] > 0 for doc in done)
    cells = sum(doc["judged"] for doc in docs)
    return {
        "batch_id": batch_id, "seed": batch["seed"], "created_at": batch["created_at"], "docs": docs,
        "total": len(docs), "done": len(done), "complete": len(done) == len(docs) and bool(docs),
        "wrong_docs": bad, "error_rate": bad / len(done) if done else None,
        "cells": cells, "wrong_cells": sum(doc["wrong"] for doc in docs),
    }


def spot_doc(batch_id, announcement_id, conn=None):
    with connection(conn) as c:
        batch = c.execute("SELECT announcement_ids FROM eval_spot_batches WHERE id = %s", (batch_id,)).fetchone()
        if batch is None or announcement_id not in batch["announcement_ids"]:
            raise SilverError(404, "这份公告不在这一批抽检里")
        row = c.execute("""
            SELECT s.announcement_id, s.fields, a.title, a.security_code, a.security_name, a.announced_at
            FROM eval_silver s JOIN raw_announcements a USING (announcement_id) WHERE s.announcement_id = %s
        """, (announcement_id,)).fetchone()
        judged = _verdicts(c, batch_id).get(announcement_id, {})
    ids = batch["announcement_ids"]
    at = ids.index(announcement_id)
    cells = [{"field": name, "label": FIELD_LABELS[name], "cell": row["fields"].get(name),
              "verdict": judged.get(name, {}).get("verdict"), "note": judged.get(name, {}).get("note")}
             for name in FIELDS]
    return {**{key: row[key] for key in row if key != "fields"}, "cells": cells, "batch_id": batch_id,
            "position": at + 1, "total": len(ids), "previous": ids[at - 1] if at else None,
            "next": ids[at + 1] if at + 1 < len(ids) else None}


def spot_judge(batch_id, announcement_id, verdicts, *, role="research", conn=None):
    """记这一份里若干格的判定。verdicts: [{field, verdict, note}]。"""
    with connection(conn) as c:
        batch = c.execute("SELECT announcement_ids FROM eval_spot_batches WHERE id = %s", (batch_id,)).fetchone()
        if batch is None or announcement_id not in batch["announcement_ids"]:
            raise SilverError(404, "这份公告不在这一批抽检里")
        for item in verdicts:
            if item["field"] not in FIELDS or item["verdict"] not in ("right", "wrong"):
                raise SilverError(422, "字段或判定不对")
            c.execute("""
                INSERT INTO eval_silver_checks (batch_id, announcement_id, field, verdict, note, role_code)
                VALUES (%s, %s, %s, %s, %s, %s)
            """, (batch_id, announcement_id, item["field"], item["verdict"], item.get("note") or None, role))
    return spot_summary(batch_id, conn)


def spot_finish(batch_id, conn=None):
    """抽检做完，登记银标错误率。"""
    result = spot_summary(batch_id, conn)
    if not result["complete"]:
        raise SilverError(409, f"还没抽检完：{result['done']} / {result['total']} 份")
    common = {"lesson": 3, "version": f"抽检批次 {batch_id}", "conn": conn}
    effects.record("extract", "银标错误率", round(100 * result["error_rate"], 1), unit="%",
                   sample_size=result["total"], note=f"{result['wrong_docs']} / {result['total']} 份有错", **common)
    effects.record("extract", "银标错格率", round(100 * result["wrong_cells"] / result["cells"], 2), unit="%",
                   sample_size=result["cells"], **common)
    return result


# ---- 留出那份只看一次 ----

VIEWS = "SELECT * FROM eval_holdout_views ORDER BY id DESC"


def holdout_views(conn=None):
    with connection(conn) as c:
        return c.execute(VIEWS).fetchall()


def reveal_holdout(prompt_version, *, route="buyback", thinking=False, role="research", concurrency=4,
                   progress=None):
    """在留出那份银标上跑一次、只给分数。同一版提示词、同一条路由看过了就不再跑，告诉你什么时候看的。"""
    find = "SELECT * FROM eval_holdout_views WHERE prompt_version = %s AND route = %s AND thinking = %s"
    with db.connect() as conn:
        seen = conn.execute(find, (prompt_version, route, thinking)).fetchone()
        answers = scoring.silver_answers("holdout", conn)
    if seen:
        return {"already": True, **seen}
    if not answers:
        raise SilverError(409, "还没有留出的银标")
    summary = runner.run(runner.RunSpec(
        sample_set="silver-holdout", prompt_version=prompt_version, route=route, thinking=thinking,
        kind="holdout", group_id=f"holdout:{prompt_version}:{route}:{int(thinking)}", label="holdout",
        concurrency=concurrency), progress=progress)
    if summary["status"] != "finished" or summary["failed"]:
        raise SilverError(503, "留出那份没跑完（" + (summary["stop_reason"] or "有失败的份") + "），这次不算看过，稍后再点")
    with db.connect() as conn:
        evaluated = scoring.evaluate(scoring.run_predictions(summary["run_id"], conn), answers,
                                     scoring.level_map(conn))
        scores = {"docs": evaluated["docs"], "overall": evaluated["overall"], "fields": evaluated["fields"],
                  "levels": evaluated["levels"], "cost_avg": summary["cost_avg"],
                  "cost_total": summary["cost_total"], "total_ms_p50": summary["total_ms_p50"]}
        row = conn.execute("""
            INSERT INTO eval_holdout_views (prompt_version, route, thinking, run_id, scores, role_code)
            VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING *
        """, (prompt_version, route, thinking, summary["run_id"], Jsonb(scores), role)).fetchone()
        if row is None:
            return {"already": True, **conn.execute(find, (prompt_version, route, thinking)).fetchone()}
        if evaluated["overall"]["f1"] is not None:
            effects.record("extract", "留出银标 F1", round(100 * evaluated["overall"]["f1"], 1), unit="%",
                           version=f"{prompt_version}/{route}", lesson=5, sample_size=evaluated["docs"],
                           note="只看一次", conn=conn)
    return {"already": False, **row}
