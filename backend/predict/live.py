"""事前登记、按行情结算和独立核验。批处理和网页共用这些事务内操作。"""

from bisect import bisect_left
from collections import defaultdict
from dataclasses import astuple, replace
from datetime import datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal, localcontext
from itertools import batched

from psycopg.types.json import Jsonb

from backend.catalog.rules import SHANGHAI, TradingCalendar
from backend.common import alerts, effects, llm
from backend.ledger import GENESIS_HASH, LedgerEntry, compute_hash, first_broken_row
from backend.predict import titles

TARGET = "个股收益严格高于同期申万一级行业指数"
HORIZONS = (1, 5, 20)
CUTOFF = "CASE WHEN app_is_replay() THEN app_as_of() ELSE statement_timestamp() END"


def current_only(conn):
    if conn.execute("SELECT app_is_replay() AS replay").fetchone()["replay"]:
        raise ValueError("请将顶栏切回现在，再执行写入操作")


def verify(conn, *, _copy=False):
    table = "predict_ledger_drill" if _copy else "prediction_signal_ledger"
    anchors = {}
    if not _copy:
        anchors = {
            r["ledger_rows"]: r["head_hash"]
            for r in conn.execute(f"""
            SELECT ledger_rows, head_hash FROM predict_chain_anchors
            WHERE created_at <= {CUTOFF} AND ledger_rows > 0
        """)
        }
    count, head, anchor_mismatch = 0, GENESIS_HASH, None
    with conn.cursor(name="predict_verify_rows") as cursor:
        cursor.execute(f"SELECT * FROM {table} WHERE registered_at <= {CUTOFF} ORDER BY id")

        def entries():
            nonlocal count, head, anchor_mismatch
            for row in cursor:
                count += 1
                head = row["row_hash"]
                if count in anchors and anchors[count] != head and anchor_mismatch is None:
                    anchor_mismatch = count
                yield LedgerEntry(**row)

        chain = entries()
        broken = first_broken_row(chain)
        if broken:
            # 核验器在首个断点返回，继续清点后缀有多少行失去可信前缀。
            for _ in chain:
                pass
    if anchors and max(anchors) > count and anchor_mismatch is None:
        anchor_mismatch = count + 1
    if anchor_mismatch is not None:
        broken = min(anchor_mismatch, broken) if broken is not None else anchor_mismatch
    return {
        "rows": count,
        "ok": broken is None,
        "first_broken": broken,
        "affected": max(0, count - broken + 1) if broken else 0,
        "head_hash": head,
    }


def drill_counts(conn, source):
    row = conn.execute(
        f"""
        SELECT count(*) AS attempts,count(*) FILTER (WHERE detected) AS detected_count
        FROM predict_tamper_drills WHERE source=%s AND created_at <= {CUTOFF}
    """,
        (source,),
    ).fetchone()
    return {
        **row,
        "source": source,
        "rate": row["detected_count"] / row["attempts"] if row["attempts"] else None,
    }


def _replay_copy(conn, demo, pool=None, feature_set="title"):
    # 从同一批已经揭晓的回放构造副本。虚构数据只能由回滚测试显式选中。
    rows = conn.execute(
        f"""
        WITH last_run AS (
            SELECT id FROM predict_runs
            WHERE kind='replay' AND created_at <= {CUTOFF}
              AND (config->>'pool'='demo')=%s
              AND (%s::text IS NULL OR config->>'pool'=%s)
              AND coalesce(config->>'feature_set','title')=%s
              AND EXISTS (SELECT 1 FROM predict_replay_predictions WHERE run_id=predict_runs.id
                          AND available_at <= {CUTOFF})
            ORDER BY id DESC LIMIT 1)
        SELECT p.available_at,p.probability,p.horizon_days FROM predict_replay_predictions p
        JOIN last_run r ON r.id=p.run_id
        WHERE p.available_at <= {CUTOFF} AND (left(p.announcement_id,7)='demo06-')=%s
        ORDER BY p.available_at,p.announcement_id,p.horizon_days LIMIT 100
    """,
        (demo, pool, pool, feature_set, demo),
    ).fetchall()
    previous = GENESIS_HASH
    for i, row in enumerate(rows, 1):
        entry = LedgerEntry(
            i,
            i,
            row["available_at"],
            TARGET,
            row["horizon_days"],
            row["probability"],
            "历史回放演练副本",
            previous,
            "",
        )
        previous = compute_hash(entry)
        conn.execute(
            """
            INSERT INTO predict_ledger_drill
              (id,event_id,registered_at,target,horizon_days,probability,model_version,
               previous_hash,row_hash) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
        """,
            astuple(replace(entry, row_hash=previous)),
        )


def setup_drill(conn, *, demo=False, pool=None, feature_set="title"):
    current_only(conn)
    # 串行操作同一张练习表；正式链用底座写入锁拍下同一份快照。
    conn.execute("SELECT pg_advisory_xact_lock(74691, 1)")
    clean = verify(conn)
    if not clean["ok"]:
        raise ValueError(f"正式账本第 {clean['first_broken']} 行已失信，请先核对正式账本")
    conn.execute("TRUNCATE predict_ledger_drill")
    source = "live" if clean["rows"] else "replay"
    if source == "live":
        conn.execute(f"""
            INSERT INTO predict_ledger_drill SELECT * FROM prediction_signal_ledger
            WHERE registered_at <= {CUTOFF}
        """)
    else:
        source = "demo" if demo else "replay"
        _replay_copy(conn, demo, pool, feature_set)
    snapshot = verify(conn, _copy=True)
    if not snapshot["rows"]:
        raise ValueError("账本和历史回放均无记录，先准备历史回放或等待首次实时登记")
    if not snapshot["ok"]:
        raise ValueError("演练副本装载后校验失败")
    return {"source": source, **snapshot}


def drill(conn, *, demo=False, pool=None, feature_set="title"):
    source = setup_drill(conn, demo=demo, pool=pool, feature_set=feature_set)["source"]
    chosen = conn.execute(
        "SELECT id, probability FROM predict_ledger_drill ORDER BY random() LIMIT 1"
    ).fetchone()
    old = chosen["probability"]
    new = old + Decimal("0.01") if old <= Decimal("0.99") else old - Decimal("0.01")
    conn.execute("UPDATE predict_ledger_drill SET probability=%s WHERE id=%s", (new, chosen["id"]))
    check = verify(conn, _copy=True)
    detected = check["first_broken"] == chosen["id"]
    conn.execute(
        """
        INSERT INTO predict_tamper_drills(source,mode,ledger_rows,tampered_row,old_value,new_value,
                                          reported_row,detected)
        VALUES (%s,'value',%s,%s,%s,%s,%s,%s)
    """,
        (source, check["rows"], chosen["id"], str(old), str(new), check["first_broken"], detected),
    )
    counts = drill_counts(conn, source)
    metric = {
        "live": "篡改查出比例",
        "replay": "回放演练篡改查出比例",
        "demo": "演练·篡改查出比例",
    }[source]
    effects.record(
        "predict",
        metric,
        round(100 * counts["rate"], 12),
        unit="%",
        lesson=11,
        sample_size=counts["attempts"],
        version=source,
        conn=conn,
    )
    return {
        **check,
        **counts,
        "detected": detected,
        "tampered_row": chosen["id"],
        "old_probability": old,
        "new_probability": new,
    }


def register(conn, *, route="qwen-flash", feature_set="title"):
    """只登记可用以后、第一个收盘之前的预测，错过窗口永不补登。"""
    from . import market, memory, model, weights

    current_only(conn)
    conn.execute("SELECT pg_advisory_xact_lock(74691, 106)")
    calendar = TradingCalendar.load()
    now = conn.execute("SELECT clock_timestamp() AS t").fetchone()["t"].astimezone(SHANGHAI)
    # 每个候选的可用时间最早是上一个交易日收盘，包括周末和长假。
    day = now.date() - timedelta(days=1)
    while day >= calendar.start and not calendar.trading_day(day):
        day -= timedelta(days=1)
    window = datetime.combine(day, time(15), SHANGHAI)
    rule = conn.execute(f"""
        SELECT id, choices FROM predict_rule_cards WHERE created_at <= {CUTOFF}
        ORDER BY id DESC LIMIT 1
    """).fetchone()
    choices = rule["choices"] if rule else {}
    pool = choices.get("pool", "first_plan")
    candidates = conn.execute(
        """
        SELECT DISTINCT ON (a.available_at,a.announcement_id) k.id,
               a.announcement_id,a.security_code,a.available_at,a.title
        FROM raw_announcements a JOIN fn_buyback_events_as_of(app_as_of()) k USING(announcement_id)
        WHERE a.available_at >= %s AND a.available_at < app_as_of()
          AND a.topic='share_buyback' AND left(a.announcement_id,7)<>'demo06-'
        ORDER BY a.available_at,a.announcement_id,k.revision DESC,k.id DESC
    """,
        (window,),
    ).fetchall()
    if not candidates:
        return {"registered": 0, "skipped": 0, "reasons": {}}
    starts = set()
    if pool == "first_plan":
        rows = conn.execute(
            """
            SELECT announcement_id, security_code, available_at,title FROM raw_announcements
            WHERE topic='share_buyback' AND security_code=ANY(%s)
              AND available_at BETWEEN %s AND app_as_of()
        """,
            (list({r["security_code"] for r in candidates}), window - titles.ROUND_GAP),
        )
        starts = titles.mark_round_starts(rows)
    inserted = 0
    reasons = {}
    for e in candidates:

        def skip(reason):
            reasons[reason] = reasons.get(reason, 0) + 1

        if not titles.in_pool(pool, titles.stage_of(e["title"]), e["announcement_id"] in starts):
            skip("不在规则卡样本内")
            continue
        entry = market.Market.entry_date(e["available_at"])
        if entry is None:
            skip("交易日历未覆盖首个收盘")
            continue
        end = datetime.combine(entry, time(15), SHANGHAI)
        if now >= end:
            skip("已过登记窗口")
            continue
        seen = conn.execute(
            """
            SELECT 1 FROM predict_live_inputs WHERE announcement_id=%s
            UNION ALL SELECT 1 FROM prediction_signal_ledger l JOIN fn_buyback_events_as_of(app_as_of()) k
              ON k.id=l.event_id WHERE k.announcement_id=%s LIMIT 1
        """,
            (e["announcement_id"], e["announcement_id"]),
        ).fetchone()
        if seen:
            skip("已经登记")
            continue
        info = conn.execute(
            """
            SELECT sw_level1_industry FROM pit_daily_market
            WHERE security_code=%s AND available_at < %s AND available_at <= app_as_of()
            ORDER BY trade_date DESC LIMIT 1
        """,
            (e["security_code"], e["available_at"]),
        ).fetchone()
        if not info:
            skip("缺少事前行业或行情")
            continue
        try:
            preds = model.live_probabilities(
                conn, e["announcement_id"], pool=pool, feature_set=feature_set
            )
            if not all(h in preds for h in HORIZONS):
                raise ValueError("三个期限的训练模型尚未齐备")
        except ValueError as exc:
            skip(str(exc))
            continue
        try:
            judgment = memory.live_judgment(conn, e["announcement_id"], route=route)
        except llm.LLMError as exc:
            judgment = None
            alerts.fire(
                "warning",
                "predict",
                "实时大模型信号暂缺，本次保留逻辑回归预测",
                detail=type(exc).__name__,
                dedup_key="predict-live-llm",
                conn=conn,
            )
        active = weights.active_weights(conn, 20)
        # 一条语句先固定真实数据库时钟，判窗口与写入 3 个期限共用这个时刻。
        conn.execute("SELECT pg_advisory_xact_lock(74691, 1)")
        instant = conn.execute("SELECT clock_timestamp() AS t").fetchone()["t"]
        if not e["available_at"] < instant < end:
            skip("已过登记窗口")
            continue
        for horizon in HORIZONS:
            pred = preds[horizon]
            machine = Decimal(str(pred["probability"]))
            average = Decimal(str(pred["base_probability"]))
            vote = judgment if horizon == 20 else None
            snapshot = {"rule_id": rule["id"] if rule else 0}
            if vote is not None:
                probabilities = {"lr": float(machine), "llm": float(vote), "base": float(average)}
                snapshot.update(active)
                snapshot["weighted_probability"] = sum(
                    active[k] * p for k, p in probabilities.items()
                )
                snapshot["fixed_probability"] = sum(probabilities.values()) / len(probabilities)
            row = conn.execute(
                """
                INSERT INTO prediction_signal_ledger(event_id,registered_at,target,horizon_days,
                                                      probability,model_version)
                VALUES (%s,%s,%s,%s,%s,%s) RETURNING id
            """,
                (e["id"], instant, TARGET, horizon, machine, pred["model_version"]),
            ).fetchone()
            conn.execute(
                """
                INSERT INTO predict_live_inputs
                  (ledger_id,announcement_id,security_code,available_at,entry_date,industry,
                   base_probability,llm_probability,weights)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """,
                (
                    row["id"],
                    e["announcement_id"],
                    e["security_code"],
                    e["available_at"],
                    entry,
                    info["sw_level1_industry"],
                    average,
                    vote,
                    Jsonb(snapshot),
                ),
            )
            inserted += 1
    return {"registered": inserted, "skipped": sum(reasons.values()), "reasons": reasons}


def _settlement_rows(conn, settled):
    # 老账没有快照，按原公告和登记时刻还原；过窗的旧记录不能混作事前预测。
    return conn.execute(
        f"""
        SELECT l.*, coalesce(i.security_code,k.security_code) AS security_code,
               coalesce(i.available_at,k.available_at) AS available_at,
               i.industry,i.entry_date,s.stock_return,s.industry_return,s.outcome,s.brier_error,s.settled_at
        FROM prediction_signal_ledger l
        LEFT JOIN predict_live_inputs i ON l.id=i.ledger_id
        LEFT JOIN fn_buyback_events_as_of({CUTOFF}) k ON k.id=l.event_id AND i.ledger_id IS NULL
        LEFT JOIN prediction_settlements s ON s.ledger_id=l.id AND s.settled_at<={CUTOFF}
        WHERE l.registered_at <= {CUTOFF} AND (s.ledger_id IS NOT NULL)=%s
        ORDER BY l.id
    """,
        (settled,),
    ).fetchall()


def _calculate(conn, settled):
    from . import market

    pending = defaultdict(list)
    days = market.trading_days()
    for row in _settlement_rows(conn, settled):
        available = row["available_at"]
        if available is None:
            yield row, None, "缺少公告可用时间"
            continue
        entry = row["entry_date"] or market.Market.entry_date(available)
        if not entry or not available < row["registered_at"] < datetime.combine(
            entry, time(15), SHANGHAI
        ):
            yield row, None, "原登记不在事前窗口中或交易日历不完整"
            continue
        exit_index = bisect_left(days, entry) + row["horizon_days"]
        if exit_index >= len(days):
            yield row, None, "交易日历尚未覆盖到期日"
            continue
        pending[row["security_code"]].append((row, entry, days[exit_index]))
    if not pending:
        return
    # 原行业点位在换行业后也需要保留。逐股行情按证券分批读，内存不随市场证券数增长。
    first = min(entry for group in pending.values() for _, entry, _ in group)
    last = max(end for group in pending.values() for _, _, end in group)
    indices = market.Market.industry_levels(conn, start=first, end=last)
    for codes in batched(pending, 128):
        rows = [item for code in codes for item in pending[code]]
        earliest = min(row["available_at"] for row, _, _ in rows)
        start = market.Market.prior_date(earliest) or min(entry for _, entry, _ in rows)
        data = market.Market.load(
            conn, codes=codes, start=start, end=max(r[2] for r in rows), indices=indices
        )
        for row, entry, _ in rows:
            label = data.label(
                row["security_code"],
                row["available_at"],
                row["horizon_days"],
                industry=row["industry"],
                entry_date=entry,
            )
            yield row, label, "未到期或缺少可用的股价、原行业指数"


def recheck(conn):
    mismatches = []
    checked = 0
    for row, label, reason in _calculate(conn, True):
        checked += 1
        if label:
            with localcontext() as precision:
                precision.prec = max(40, 2 * len(row["probability"].as_tuple().digits) + 4)
                # PostgreSQL numeric 的 power() 按结果列的小数位数舍入。
                scale = Decimal(1).scaleb(row["brier_error"].as_tuple().exponent)
                error = ((row["probability"] - label["outcome"]) ** 2).quantize(
                    scale, ROUND_HALF_UP
                )
            if (
                label["stock_return"] == row["stock_return"]
                and label["industry_return"] == row["industry_return"]
                and label["outcome"] == row["outcome"]
                and error == row["brier_error"]
            ):
                continue
            reason = "原行情复算与已写入结算不同"
        mismatches.append({"ledger_id": row["id"], "reason": reason})
    return {"checked": checked, "mismatches": mismatches}


def _scores(conn):
    from .model import scores

    rows = conn.execute(f"""
        SELECT l.id,l.horizon_days,l.probability,l.model_version,
               coalesce(i.weights->>'rule_id','0') AS rule_id,i.base_probability,s.outcome
        FROM prediction_signal_ledger l JOIN predict_live_inputs i ON i.ledger_id=l.id
        JOIN prediction_settlements s ON s.ledger_id=l.id
        WHERE l.registered_at<={CUTOFF} AND s.settled_at<={CUTOFF}
        ORDER BY l.id
    """).fetchall()
    latest = {}
    groups = {}
    for row in rows:
        key = (row["horizon_days"], row["model_version"], row["rule_id"])
        groups.setdefault(key, []).append(row)
        latest[row["horizon_days"]] = key
    results = {}
    for h in HORIZONS:
        key = latest.get(h, (h, None, None))
        group = groups.get(key, [])
        labels = [r["outcome"] for r in group]
        results[h] = {
            "model_version": key[1],
            "rule_id": key[2],
            "model": scores(labels, [float(r["probability"]) for r in group]),
            "base": scores(labels, [float(r["base_probability"]) for r in group]),
        }
    return results


def settle(conn):
    current_only(conn)
    conn.execute("SELECT pg_advisory_xact_lock(74691, 107)")
    settled = pending = 0
    for row, label, _ in _calculate(conn, False):
        if not label:
            pending += 1
            continue
        changed = conn.execute(
            """
            INSERT INTO prediction_settlements (ledger_id,probability,stock_return,industry_return)
            VALUES (%s,%s,%s,%s) ON CONFLICT(ledger_id) DO NOTHING
        """,
            (row["id"], row["probability"], label["stock_return"], label["industry_return"]),
        )
        settled += changed.rowcount
    conn.execute("SELECT pg_advisory_xact_lock(74691, 1)")
    verification = verify(conn)
    check = recheck(conn)
    if not verification["ok"] or check["mismatches"]:
        alerts.fire(
            "critical",
            "predict",
            "实时账本核验发现差异",
            detail=f"首处断链 {verification['first_broken']}，结算差异 {len(check['mismatches'])} 条",
            dedup_key="predict-ledger-check",
            conn=conn,
        )
    elif verification["rows"]:
        conn.execute(
            """
            INSERT INTO predict_chain_anchors(ledger_rows,head_hash)
            SELECT %s,%s WHERE NOT EXISTS (SELECT 1 FROM predict_chain_anchors
                WHERE ledger_rows=%s AND head_hash=%s)
        """,
            (verification["rows"], verification["head_hash"]) * 2,
        )
    if settled:
        for h, by_route in _scores(conn).items():
            for route in ("model", "base"):
                score = by_route[route]
                if not score["n"]:
                    continue
                for metric, key in (("布里尔分数", "brier"), ("校准偏差", "ece")):
                    name = "逻辑回归" if route == "model" else "历史平均"
                    effects.record(
                        "predict",
                        f"实时{h}日{name}{metric}",
                        round(score[key], 12),
                        version=f"{by_route['model_version']}/规则{by_route['rule_id']}",
                        lesson=11,
                        sample_size=score["n"],
                        conn=conn,
                    )
    return {"settled": settled, "pending": pending, "verification": verification, "recheck": check}


def dashboard(conn):
    chain = verify(conn)
    rows = conn.execute(f"""
        SELECT l.id,l.event_id,l.registered_at,l.target,l.model_version,l.horizon_days,l.probability,
               i.announcement_id,i.security_code,i.entry_date,i.industry,i.base_probability,
               i.weights->>'rule_id' AS rule_id,i.weights->'weighted_probability' AS weighted_probability,
               i.weights->'fixed_probability' AS fixed_probability,
               s.settled_at,s.stock_return,s.industry_return,s.outcome,s.brier_error
        FROM prediction_signal_ledger l LEFT JOIN predict_live_inputs i ON i.ledger_id=l.id
        LEFT JOIN prediction_settlements s ON s.ledger_id=l.id AND s.settled_at<={CUTOFF}
        WHERE l.registered_at <= {CUTOFF} ORDER BY l.id DESC LIMIT 40
    """).fetchall()
    n = conn.execute(f"""
        SELECT count(*) AS n FROM prediction_settlements s JOIN prediction_signal_ledger l ON s.ledger_id=l.id
        WHERE s.settled_at<={CUTOFF} AND l.registered_at<={CUTOFF}
    """).fetchone()["n"]
    return {
        "chain": chain,
        "registered": chain["rows"],
        "settled": n,
        "recent": rows,
        "scores": [{"horizon": h, "n": g["model"]["n"], **g} for h, g in _scores(conn).items()],
        "drills": drill_counts(conn, "live" if chain["rows"] else "replay"),
    }
