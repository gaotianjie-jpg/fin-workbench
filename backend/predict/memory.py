"""同一份时点事件卡做原名、隐名两种判断，只给已经配成对的回答计分。"""

from collections import defaultdict
from datetime import date, datetime, time
from statistics import mean

from psycopg.types.json import Jsonb

from backend.catalog.rules import SHANGHAI
from backend.common import db, effects, llm
from backend.predict.market import Market
from backend.predict.titles import STAGE_NAMES, stage_of

PURPOSE = "predict_memory"
DEFAULT_BATCH = "memory-v1"
VARIANTS = ("named", "masked")


def batch_name(pool, features):
    group = "" if pool == "first_plan" else "-all"
    fields = "" if features == "title" else "-extract"
    return f"memory{group}{fields}-v1"


def latest_batch(conn, pool, features):
    """按页面所选样本和特征显示最近一次正式实验，包括主控扩容后的新批次。"""
    row = conn.execute("""
        SELECT label FROM predict_runs WHERE kind='memory_sample'
          AND config->'settings'->>'pool'=%s AND config->'settings'->>'feature_set'=%s
          AND (NOT app_is_replay() OR created_at<=app_as_of()) ORDER BY id DESC LIMIT 1
    """, (pool, features)).fetchone()
    return row["label"] if row else batch_name(pool, features)


def _event_card(conn, key):
    row = conn.execute("""
        SELECT a.announcement_id,a.security_name,a.security_code,a.available_at,a.title,
               e.amount_lower,e.amount_upper,e.price_cap,m.sw_level1_industry AS industry
        FROM raw_announcements a
        LEFT JOIN LATERAL (
            SELECT amount_lower,amount_upper,price_cap FROM fn_buyback_events_as_of(LEAST(a.available_at,app_as_of()))
            WHERE announcement_id=a.announcement_id ORDER BY revision DESC,id DESC LIMIT 1
        ) e ON true
        LEFT JOIN LATERAL (
            SELECT sw_level1_industry FROM pit_daily_market
            WHERE security_code=a.security_code AND available_at < a.available_at
            ORDER BY trade_date DESC LIMIT 1
        ) m ON true
        WHERE a.announcement_id=%s AND a.available_at<=app_as_of()
    """, (key,)).fetchone()
    if row is None:
        raise ValueError("指定时点尚无这份公告")
    return row


def event_messages(event, variant):
    """只取固定字段，正文、原始标题、文件名、公告编号均不进提示词。"""
    if variant not in VARIANTS:
        raise ValueError("问法应为原名或隐名")
    named = variant == "named"
    fields = [
        ("公司", event["security_name"] if named else "某公司"),
        ("证券代码", event["security_code"] if named else "某代码"),
        ("年份", str(event["available_at"].astimezone(SHANGHAI).year) if named else "某年"),
        ("公告阶段", event["stage_name"] if "stage_name" in event else STAGE_NAMES[stage_of(event["title"])]),
        ("申万一级行业", event.get("industry")),
        ("金额下限（元）", event.get("amount_lower")), ("金额上限（元）", event.get("amount_upper")),
        ("回购价格上限（元）", event.get("price_cap")),
    ]
    body = "\n".join(f"{label}：{'未披露' if value is None else value}" for label, value in fields)
    return [
        {"role": "system", "content": "根据提供的回购事件卡预测股票从公告可用后的第一个收盘价起，"
         "之后20个交易日的收益是否严格大于所属申万一级行业指数收益。仅返回一个JSON对象，"
         '形如 {"wins":1}。wins 只能取整数1（跑赢）或0（未跑赢）。'},
        {"role": "user", "content": body},
    ]


def ask(event, variant, route, *, trace_id=None, purpose=PURPOSE):
    answer = llm.chat(event_messages(event, variant), purpose=purpose, route=route,
                      temperature=0, thinking=False, max_tokens=64, json_mode=True, trace_id=trace_id)
    value = answer.data.get("wins") if isinstance(answer.data, dict) else None
    if answer.finish_reason != "stop" or not answer.model or type(value) is not int or value not in (0, 1):
        raise llm.LLMBadResponse("没有取得带模型名称、正常结束的 0 或 1 判断，保留断点")
    return answer, value


def _store(conn, *, batch, event, variant, repeat, route, answer, judgment, outcome=None):
    conn.execute("""
        INSERT INTO predict_llm_judgments (batch,announcement_id,variant,repeat,horizon_days,
            route,model,judgment,outcome,available_at,cost_usd)
        VALUES (%s,%s,%s,%s,20,%s,%s,%s,%s,%s,%s)
    """, (batch, event["announcement_id"], variant, repeat, route, answer.model, judgment,
          outcome, event["available_at"], answer.cost_usd))


def _lock(conn, key):
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 106))", (key,))


def live_judgment(conn, announcement_id, *, route="qwen-flash", trace_id=None):
    """实时三路算例只使用进场前得到的判断，过时或回放都不得补做。"""
    if conn.execute("SELECT app_is_replay() AS replay").fetchone()["replay"]:
        return None
    _lock(conn, f"live-v1/{announcement_id}")
    event = _event_card(conn, announcement_id)
    entry = Market.entry_date(event["available_at"])
    if entry is None:
        return None
    deadline = datetime.combine(entry, time(15), SHANGHAI)
    if conn.execute("SELECT clock_timestamp() >= %s AS late", (deadline,)).fetchone()["late"]:
        return None
    old = conn.execute("""
        SELECT judgment FROM predict_llm_judgments WHERE batch='live-v1' AND announcement_id=%s
        AND variant='masked' AND repeat=1 AND horizon_days=20 AND created_at < %s
    """, (announcement_id, deadline)).fetchone()
    if old:
        return old["judgment"]
    answer, judgment = ask(event, "masked", route, purpose="predict_live", trace_id=trace_id)
    if conn.execute("SELECT clock_timestamp() >= %s AS late", (deadline,)).fetchone()["late"]:
        return None
    _store(conn, batch="live-v1", event=event, variant="masked", repeat=1, route=route,
           answer=answer, judgment=judgment)
    return judgment


def _candidates(conn, limit, smoke, pool, feature_set):
    if smoke:
        return conn.execute("""
            SELECT announcement_id, NULL::integer AS outcome FROM raw_announcements a
            WHERE topic='share_buyback' AND available_at <= app_as_of()
              AND announcement_id NOT LIKE 'demo06-%%' AND title ~ '回购.*(预案|方案)'
              AND title !~ '激励|限制性|质押|调整|变更'
              AND NOT EXISTS (SELECT 1 FROM predict_splits s WHERE s.pool<>'demo' AND
                  (a.available_at AT TIME ZONE 'Asia/Shanghai')::date >= s.sealed_start)
            ORDER BY available_at,announcement_id LIMIT %s
        """, (limit,)).fetchall()
    return conn.execute("""
        WITH latest AS (SELECT id FROM predict_runs WHERE kind='replay' AND config->>'pool'=%s AND config->>'feature_set'=%s
                          AND config->>'horizon'='20'
                        ORDER BY id DESC LIMIT 1)
        SELECT announcement_id,outcome,run_id FROM predict_replay_predictions
        WHERE run_id=(SELECT id FROM latest) AND horizon_days=20 AND segment='tune'
          AND available_at <= app_as_of() AND announcement_id NOT LIKE 'demo06-%%'
        ORDER BY md5(announcement_id),announcement_id LIMIT %s
    """, (pool, feature_set, limit)).fetchall()


def _manifest(batch, route, limit, smoke, cutoff, pool, feature_set):
    with db.session() as conn:
        _lock(conn, "manifest/" + batch)
        settings = {"route": route, "limit": limit, "smoke": smoke, "cutoff": str(cutoff) if cutoff else None}
        if not smoke:
            if pool not in {"first_plan", "all"} or feature_set not in {"title", "extract"}:
                raise ValueError("记忆检验需要明确的真实样本池和特征组")
            settings.update(pool=pool, feature_set=feature_set)
        old = conn.execute("""
            SELECT config FROM predict_runs WHERE kind='memory_sample' AND label=%s ORDER BY id LIMIT 1
        """, (batch,)).fetchone()
        if old:
            if old["config"]["settings"] != settings:
                raise ValueError("批次的路由、日期分组或样本规模与已保存的清单不同，请使用新批次名")
            return old["config"]["sample"]
        sample = _candidates(conn, limit, smoke, pool, feature_set)
        if not sample:
            raise ValueError("没有可评分的真实验证段 20 日样本，请先装行情并生成历史回放")
        for item in sample:
            event = _event_card(conn, item["announcement_id"])
            item["card"] = {
                "security_name": event["security_name"], "security_code": event["security_code"],
                "available_at": event["available_at"].isoformat(),
                "stage_name": STAGE_NAMES[stage_of(event["title"])], "industry": event["industry"],
                **{field: str(event[field]) if event[field] is not None else None
                   for field in ("amount_lower", "amount_upper", "price_cap")},
            }
        conn.execute("""
            INSERT INTO predict_runs(kind,label,config) VALUES ('memory_sample',%s,%s)
        """, (batch, Jsonb({"settings": settings, "replay_run_id": sample[0].get("run_id"), "sample": sample})))
        return sample


def _one_answer(conn, batch, item, variant, repeat, route):
    key = item["announcement_id"]
    _lock(conn, f"{batch}/{key}/{variant}/{repeat}")
    old = conn.execute("""
        SELECT id FROM predict_llm_judgments WHERE batch=%s AND announcement_id=%s
        AND variant=%s AND repeat=%s AND horizon_days=20
    """, (batch, key, variant, repeat)).fetchone()
    if old:
        return
    if "card" in item:
        event = {**item["card"], "announcement_id": key,
                 "available_at": datetime.fromisoformat(item["card"]["available_at"])}
    else:  # 已跑完的小样本旧清单没有快照，仅允许复用已保存回答。
        raise ValueError("历史清单缺事件卡快照，请使用新批次名继续配对")
    answer, judgment = ask(event, variant, route)
    _store(conn, batch=batch, event=event, variant=variant, repeat=repeat, route=route,
           answer=answer, judgment=judgment, outcome=item["outcome"])


def run_batch(*, limit=2, repeats=1, route="qwen-flash", cutoff=None, batch=DEFAULT_BATCH, smoke=False,
              pool="first_plan", feature_set="title"):
    if limit <= 0 or not 1 <= repeats <= 3:
        raise ValueError("样本数必须大于零，重复次数取 1 至 3")
    if batch.startswith(("demo", "live")) or batch.startswith("smoke") != smoke:
        raise ValueError("烟测使用 smoke 开头的独立批次，真实实验使用独立名称")
    sample = _manifest(batch, route, limit, smoke, cutoff, pool, feature_set)
    for item in sample:
        for repeat in range(1, repeats + 1):
            for variant in VARIANTS:
                with db.session() as conn:
                    _one_answer(conn, batch, item, variant, repeat, route)
    with db.session() as conn:
        result = summary(conn, batch=batch, cutoff=cutoff)
        if result["pairs"] and not smoke:
            _lock(conn, "score/" + batch)
            previous = conn.execute("""
                SELECT value, sample_size, note FROM effect_metrics
                 WHERE stage='predict' AND metric='隐名前后命中率差' AND version=%s AND lesson=12
                 ORDER BY id DESC LIMIT 1
            """, (batch,)).fetchone()
            note = f"完成配对 {result['pairs']} 组"
            recorded_gap = round(result["gap_pp"], 12)
            if not previous or (float(previous["value"]), previous["sample_size"], previous["note"]) != (
                    recorded_gap, result["events"], note):
                effects.record("predict", "隐名前后命中率差", recorded_gap, unit="百分点",
                               version=batch, lesson=12, sample_size=result["events"], note=note, conn=conn)
        return result


def _score(pairs):
    if not pairs:
        return {"pairs": 0, "named_accuracy": None, "masked_accuracy": None, "gap_pp": None}
    named = mean(pair[0]["judgment"] == pair[0]["outcome"] for pair in pairs)
    masked = mean(pair[1]["judgment"] == pair[0]["outcome"] for pair in pairs)
    return {"pairs": len(pairs), "named_accuracy": named, "masked_accuracy": masked,
            "gap_pp": 100 * (named - masked)}


def summarize_rows(rows, *, cutoff=None, noise_pp=None):
    cutoff = date.fromisoformat(cutoff) if isinstance(cutoff, str) else cutoff
    if noise_pp is not None and not 0 <= noise_pp <= 100:
        raise ValueError("正常波动须为 0 到 100 个百分点")
    by_key = defaultdict(dict)
    for row in rows:
        by_key[row["announcement_id"], row["repeat"]][row["variant"]] = row
    pairs, unscored = [], 0
    for answers in by_key.values():
        named, masked = answers.get("named"), answers.get("masked")
        if (not named or not masked or named["outcome"] is None or named["outcome"] != masked["outcome"]
                or not named["model"] or named["model"] != masked["model"]):
            unscored += 1
            continue
        pairs.append((named, masked))
    before, after = [], []
    if cutoff:
        for pair in pairs:
            group = before if pair[0]["available_at"].astimezone(SHANGHAI).date() <= cutoff else after
            group.append(pair)
    prior, later = _score(before), _score(after)
    conclusion = "需核实知识截止日，并提供正常波动和截止日前后两组完整样本。"
    if noise_pp is not None and before and after:
        conclusion = ("截止日前差值超过正常波动，截止日后未超过，存在记忆影响迹象。"
                      if prior["gap_pp"] > noise_pp >= later["gap_pp"]
                      else "本批两组差值未同时满足记忆影响判定条件。")
    return dict(_score(pairs), before=prior, after=later, cutoff=str(cutoff) if cutoff else None,
                noise_pp=noise_pp, conclusion=conclusion, unscored=unscored,
                models=sorted({r["model"] for r in rows if r["model"]}),
                events=len({p[0]["announcement_id"] for p in pairs}),
                named_answers=sum(r["variant"] == "named" for r in rows),
                masked_answers=sum(r["variant"] == "masked" for r in rows))


def summary(conn, batch=DEFAULT_BATCH, cutoff=None, noise_pp=None):
    settings = conn.execute("""
        SELECT config->'settings' AS settings, (config->>'replay_run_id')::bigint AS replay_run_id,
               jsonb_array_length(config->'sample') AS sample_size FROM predict_runs
        WHERE kind='memory_sample' AND label=%s AND (NOT app_is_replay() OR created_at <= app_as_of())
        ORDER BY id LIMIT 1
    """, (batch,)).fetchone()
    if cutoff is None and settings:
        cutoff = settings["settings"].get("cutoff")
    rows = conn.execute("""
        SELECT announcement_id,repeat,variant,model,judgment,outcome,available_at
        FROM predict_llm_judgments WHERE batch=%s AND horizon_days=20
          AND available_at <= app_as_of() AND (NOT app_is_replay() OR created_at <= app_as_of())
        ORDER BY announcement_id,repeat,variant
    """, (batch,)).fetchall()
    manifest = None
    if settings:
        saved = settings["settings"]
        manifest = {key: saved.get(key) for key in ("pool", "feature_set", "route", "cutoff", "smoke")}
        manifest.update(replay_run_id=settings["replay_run_id"], requested_limit=saved["limit"],
                        sample_size=settings["sample_size"])
    return {"batch": batch, "manifest": manifest, **summarize_rows(rows, cutoff=cutoff, noise_pp=noise_pp)}
