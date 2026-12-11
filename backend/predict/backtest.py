"""预测课的时间切分、逐月回放、只开一次的封存、审报告与破坏性检验。"""

from collections import defaultdict
from datetime import timedelta
from itertools import batched

import numpy as np
from psycopg.types.json import Jsonb

from backend.catalog.rules import SHANGHAI
from backend.common import effects
from backend.evals import gold_ids
from backend.predict import model
from backend.predict.market import Market, trading_days
from backend.predict.titles import in_pool, mark_round_starts, stage_of

VISIBLE = "(NOT app_is_replay() OR created_at <= app_as_of())"
HORIZONS = (1, 5, 20)
VERSION = "lr06-v1"
REPORT_ITEMS = [
    ("A", "开发期和复核期依照交易日历排序，中间留出二十个交易日。"),
    ("B", "月底随附行情表补齐每份公告的趋势字段。趋势取本次观察期两端的个股涨幅减行业涨幅。"),
    ("C", "将开发期与复核期特征合并计算均值和标准差，统一各栏的量纲。"),
    ("D", "将个股后复权收盘价与同日的申万一级行业点位分别计算收益。"),
    ("E", "在复核期比较四组正则强度，选用复核期布里尔分数最低的一组报告该期成绩。"),
    ("F", "预测概率与跑赢结果的差平方，逐条平均，数值越小越好。"),
]
# 判题键只保存在服务端；给前端的是段落号和报告正文。
REPORT_KEY = {"B", "C", "E"}


def _writable(conn):
    if conn.execute("SELECT app_is_replay() AS replay").fetchone()["replay"]:
        raise ValueError("历史时点只可查看当时已保存的结果，切回现在后才能运行")


def _check_pool(pool):
    if pool not in {"first_plan", "all", "demo"}:
        raise ValueError("样本池应为首次预案、全部回购或虚构演练")


def _check_feature_set(feature_set):
    if feature_set not in {"title", "extract"}:
        raise ValueError("特征组应为标题与行情或加抽取字段")


def _split_key(pool, feature_set):
    # 各种真实股票池使用同一日历切分，避免换池提前看到封存期。
    return "demo" if pool == "demo" else "buyback"


def _split(conn, pool, feature_set):
    return conn.execute(
        f"SELECT * FROM predict_splits WHERE pool=%s AND {VISIBLE} ORDER BY id LIMIT 1",
        (_split_key(pool, feature_set),),
    ).fetchone()


def _events(conn, pool, *, end=None):
    _check_pool(pool)
    return conn.execute(
        """
        SELECT announcement_id, security_code,title, available_at
          FROM raw_announcements
         WHERE topic='share_buyback' AND available_at<=app_as_of()
           AND exchange IS NOT NULL
           AND ((announcement_id LIKE 'demo06-%%') = %s)
           AND (%s::date IS NULL OR available_at < ((%s::date + 1)::timestamp
                                                       AT TIME ZONE 'Asia/Shanghai'))
         ORDER BY available_at,announcement_id
    """,
        (pool == "demo", end, end),
    ).fetchall()


def _day(event):
    return event["available_at"].astimezone(SHANGHAI).date()


def _make_split(conn, pool, feature_set):
    events = _events(conn, pool)
    bounds = conn.execute(
        """
        SELECT min(trade_date) AS lo,max(trade_date) AS hi FROM pit_daily_market
         WHERE available_at<=app_as_of() AND security_code=ANY(%s)
    """,
        (list({e["security_code"] for e in events}),),
    ).fetchone()
    if not events or not bounds["lo"]:
        raise ValueError("缺少公告对应的历史行情，待工作流04载入")
    lo = max(_day(events[0]), bounds["lo"])
    hi = min(_day(events[-1]), bounds["hi"])
    days = [d for d in trading_days() if lo <= d <= hi]
    usable = len(days) - 40
    if usable < 12:
        raise ValueError("至少需要52个交易日，含两段各20个交易日的隔离期")
    a, b = usable // 2, usable // 4
    dates = (days[0], days[a - 1], days[a + 20], days[a + 20 + b - 1], days[a + 40 + b], days[-1])
    counts = {
        name: sum(start <= _day(e) <= end for e in events)
        for name, start, end in zip(("train", "tune", "sealed"), dates[::2], dates[1::2])
    }
    return conn.execute(
        """
        INSERT INTO predict_splits (pool,train_start,train_end,tune_start,tune_end,
            sealed_start,sealed_end,gap_trading_days,counts,note)
        VALUES (%s,%s,%s,%s,%s,%s,%s,20,%s,'段内公告数按目录统计；成绩的分母只含行情齐全的样本')
        RETURNING *
    """,
        (_split_key(pool, feature_set), *dates, Jsonb(counts)),
    ).fetchone()


def _config(split, pool, feature_set, horizon):
    return {
        "split_id": split["id"],
        "pool": pool,
        "feature_set": feature_set,
        "horizon": horizon,
        "algorithm": VERSION,
    }


def _run(conn, kind, config):
    return conn.execute(
        f"""SELECT id,summary FROM predict_runs WHERE kind=%s AND config @> %s AND {VISIBLE}
             ORDER BY id DESC LIMIT 1""",
        (kind, Jsonb(config)),
    ).fetchone()


def _save(conn, kind, config, summary):
    return conn.execute(
        """
        INSERT INTO predict_runs (kind,label,config,summary) VALUES (%s,%s,%s,%s) RETURNING id
    """,
        (
            kind,
            "虚构演练" if config["pool"] == "demo" else "回购公告",
            Jsonb(config),
            Jsonb(summary),
        ),
    ).fetchone()["id"]


def _version(config):
    return f"{VERSION}/{config['split_id']}/{config['pool']}/{config['feature_set']}"


def _with_market(conn, candidates, start, end):
    by_code = defaultdict(list)
    for event, segment in candidates:
        by_code[event["security_code"]].append((event, segment))
    # 每批最多128只证券；跨行业变更用的指数按天预聚合一次。
    indices = Market.industry_levels(conn, start=start, end=end) if len(by_code) > 128 else None
    for codes in batched(sorted(by_code), 128):
        market = Market.load(conn, codes, start=start, end=end, indices=indices)
        for code in codes:
            for event, segment in by_code[code]:
                yield event, segment, market


def _samples(conn, split, pool, feature_set, horizon, *, sealed=False, delayed=False):
    # 准备与审查时的行情上界在封存开始之前；直到开封才给读到封存事件和其结算行情。
    end = split["sealed_end"] if sealed else split["tune_end"]
    days = trading_days()
    quote_end = (
        days[min(days.index(end) + horizon + 1, len(days) - 1)]
        if sealed
        else (split["sealed_start"] - timedelta(days=1))
    )
    events = _events(conn, pool, end=end)
    starts = mark_round_starts(events) if pool == "first_plan" else set()
    events = [
        e
        for e in events
        if _day(e) >= split["train_start"]
        and in_pool(
            "all" if pool == "demo" else pool, stage_of(e["title"]), e["announcement_id"] in starts
        )
    ]
    # 验证段已揭晓的样本也会参与下个月的滚动训练。
    excluded = set(gold_ids(conn)) if not sealed else set()
    ranges = ("sealed",) if sealed else ("train", "tune")
    candidates = [
        (e, seg)
        for e in events
        for seg in ranges
        if e["announcement_id"] not in excluded and split[seg + "_start"] <= _day(e) <= split[seg + "_end"]
    ]
    extras = {}
    if feature_set == "extract" and candidates:
        # 101 的函数返回各公告的全部修订，一次取数后按每份公告自己的预测时点选版本。
        ids = [event["announcement_id"] for event, _ in candidates]
        moments = [event["available_at"] for event, _ in candidates]
        rows = conn.execute(
            """
            SELECT DISTINCT ON (e.announcement_id)
                   e.announcement_id,e.stage,e.amount_lower,e.amount_upper,e.repurchased_amount
            FROM fn_buyback_events_as_of(LEAST(%s,app_as_of())) e
            JOIN unnest(%s::text[],%s::timestamptz[]) AS sample(id,cutoff)
              ON e.announcement_id=sample.id AND e.available_at<=sample.cutoff
            ORDER BY e.announcement_id,e.revision DESC,e.id DESC
            """,
            (max(moments), ids, moments),
        )
        extras = {row["announcement_id"]: row for row in rows}
        candidates = [(e, seg) for e, seg in candidates if e["announcement_id"] in extras]
    start = split[("sealed" if sealed else "train") + "_start"] - timedelta(days=70)
    samples = []
    for e, seg, market in _with_market(conn, candidates, start, quote_end):
        day = _day(e)
        extra = extras.get(e["announcement_id"])
        features = model.feature_row(market, e, extraction=extra)
        label = market.label(e["security_code"], e["available_at"], horizon)
        if features is None or label is None:
            continue
        # 收盘后可用公告，下一个收盘才入场。即使空20日，标签也可能压到下一段首日。
        next_start = {"train": split["tune_start"], "tune": split["sealed_start"]}.get(seg)
        if next_start and label["exit_date"] >= next_start:
            continue
        row = dict(**e, **label, x=features, segment=seg, day=day)
        if delayed:
            row["delayed"] = model.feature_row(market, e, lag=1, extraction=extra)
        samples.append(row)
    return sorted(samples, key=lambda r: (r["available_at"], r["announcement_id"]))


def _xy(samples, col="x"):
    return [s[col] for s in samples], [s["outcome"] for s in samples]


def _replay(conn, split, pool, feature_set, h):
    config = _config(split, pool, feature_set, h)
    if _run(conn, "replay", config):
        return
    samples = _samples(conn, split, pool, feature_set, h)
    train = [s for s in samples if s["segment"] == "train"]
    tune = [s for s in samples if s["segment"] == "tune"]
    if not tune:
        raise ValueError(f"{h}日调参段无完整行情或对应抽取字段")
    pred, means, rows = [], [], []
    # 每月首个预测前，重新训练一次；只有在该时刻之前已揭晓的历史样本能进训练集。
    for month in sorted({s["day"].strftime("%Y-%m") for s in tune}):
        group = [s for s in tune if s["day"].strftime("%Y-%m") == month]
        cutoff = group[0]["available_at"]
        history = [s for s in samples if s["known_at"] < cutoff]
        params = model.fit(*_xy(history))
        forecasts = model.predict(params, [s["x"] for s in group])
        for s, p in zip(group, forecasts, strict=True):
            pred.append(p)
            means.append(params["base"])
            rows.append(
                (
                    s["announcement_id"],
                    s["security_code"],
                    s["available_at"],
                    s["entry_date"],
                    h,
                    "tune",
                    p,
                    params["base"],
                    s["outcome"],
                    s["stock_return"],
                    s["industry_return"],
                )
            )
    y = [r[8] for r in rows]
    result = {
        "horizon": h,
        "n": len(y),
        "model": model.scores(y, pred),
        "base": model.scores(y, means),
    }
    # 候选只在调参段挑。保存定版后的参数；开封时直接读该版本，绝不再拟合。
    x, y_train = _xy(train)
    tx, ty = _xy(tune)
    candidates = [model.fit(x, y_train, penalty=r) for r in (0.5, 2.0, 8.0)]
    params = min(candidates, key=lambda p: model.scores(ty, model.predict(p, tx))["brier"])
    result["penalty"] = params["penalty"]
    result["version"] = _version(config)
    conn.execute(
        """
        INSERT INTO predict_models(version,kind,feature_set,pool,horizon_days,params,
                                   train_from,train_to,sample_size)
        VALUES (%s,'lr',%s,%s,%s,%s,%s,%s,%s)
    """,
        (
            _version(config),
            feature_set,
            pool,
            h,
            Jsonb(params),
            split["train_start"],
            max(s["exit_date"] for s in tune),
            len(train),
        ),
    )
    run_id = _save(conn, "replay", config, result)
    with conn.cursor() as cur:
        cur.executemany(
            """
            INSERT INTO predict_replay_predictions(run_id,announcement_id,security_code,available_at,
                entry_date,horizon_days,segment,probability,base_probability,outcome,stock_return,industry_return)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        """,
            [(run_id, *r) for r in rows],
        )
    for key, label in (("model", "逻辑回归"), ("base", "历史平均")):
        for field, name in (("brier", "布里尔分数"), ("ece", "校准偏差")):
            _metric(conn, config, 11, f"历史回放{h}日{label}{name}", result[key][field], len(rows))


def _metric(conn, config, lesson, name, value, n):
    effects.record(
        "predict",
        ("演练·" if config["pool"] == "demo" else "") + name,
        round(value, 12),
        lesson=lesson,
        version=_version(config),
        sample_size=n,
        conn=conn,
    )


def _report(conn, split, config):
    if _run(conn, "audit_report", config):
        return
    samples = _samples(conn, split, config["pool"], config["feature_set"], 20)
    train = [s for s in samples if s["segment"] == "train"]
    test = [s for s in samples if s["segment"] == "tune"]
    if not test:
        raise ValueError("报告需要有完整20日收益的验证事件")
    clean = model.fit(*_xy(train))
    x_test, y = _xy(test)
    clean_score = model.scores(y, model.predict(clean, x_test))["brier"]
    # 原报告逐项照正文执行：事后区间趋势、复核期参与标准化、同段挑参数再报分。
    # 修正流程只在开发段拟合、用事前特征，锁定正则强度1后到同一验证样本评估。
    for s in samples:
        s["leaky"] = {**s["x"], "区间趋势": float(s["stock_return"] - s["industry_return"])}
    train_x, train_y = _xy(train, "leaky")
    eval_x, _ = _xy(test, "leaky")
    leaky_scores = []
    for r in (0.125, 0.5, 2.0, 8.0):
        fit = model.fit(train_x, train_y, r, scale_rows=train_x + eval_x)
        leaky_scores.append(model.scores(y, model.predict(fit, eval_x))["brier"])
    original = min(leaky_scores)
    delta = clean_score - original
    markdown = (
        f"# 回购公告趋势研究复核报告\n\n验证期从{split['tune_start']}到"
        f"{split['tune_end']}。研究包含{len(train)}条开发样本和{len(test)}条验证样本。"
        f"报告的20日布里尔分数为{original:.6f}。\n\n"
        + "\n\n".join(f"**{key}**　{line}" for key, line in REPORT_ITEMS)
    )
    result = {
        "markdown": markdown,
        "items": [{"id": k, "text": v} for k, v in REPORT_ITEMS],
        "original": original,
        "clean": clean_score,
        "delta": delta,
        "n": len(test),
    }
    _save(conn, "audit_report", config, result)
    _metric(conn, config, 12, "纠正泄漏后样本外布里尔分数增加量", delta, len(test))


def prepare(conn, pool="first_plan", feature_set="title", step="all"):
    _writable(conn)
    _check_pool(pool)
    _check_feature_set(feature_set)
    step = str(step)
    if step not in {"split", "1", "5", "20", "report", "all"}:
        raise ValueError("未知的课前批处理步骤")
    conn.execute("SELECT pg_advisory_xact_lock(106011)")
    split = _split(conn, pool, feature_set) or _make_split(conn, pool, feature_set)
    for h in HORIZONS:
        if step in (str(h), "all"):
            _replay(conn, split, pool, feature_set, h)
    if step in ("report", "all"):
        _report(conn, split, _config(split, pool, feature_set, 20))
    return dashboard(conn, pool, feature_set)


def _ready(conn, pool, feature_set):
    _check_pool(pool)
    _check_feature_set(feature_set)
    split = _split(conn, pool, feature_set)
    if not split:
        raise ValueError("尚无切分，请先完成课前批处理")
    return split, _config(split, pool, feature_set, 20)


def open_seal(conn, role, pool="first_plan", feature_set="title"):
    _writable(conn)
    conn.execute("SELECT pg_advisory_xact_lock(106012)")
    split, config = _ready(conn, pool, feature_set)
    bounds = (split["sealed_start"], split["sealed_end"])
    if conn.execute(
        """
        SELECT 1 FROM predict_seal_openings WHERE sealed_range && daterange(%s,%s,'[]')
    """,
        bounds,
    ).fetchone():
        raise ValueError("这段日期已开封，请查看当时保存的成绩")
    fitted = conn.execute(
        """
        SELECT version,params FROM predict_models WHERE version=%s AND horizon_days=20
    """,
        (_version(config),),
    ).fetchone()
    if not fitted:
        raise ValueError("尚未定版20日模型，不能开启封存段")
    samples = _samples(conn, split, pool, feature_set, 20, sealed=True)
    if not samples:
        raise ValueError("封存段没有行情齐全的已到期样本，尚未开封")
    xs, y = _xy(samples)
    result = {
        "horizon": 20,
        "n": len(y),
        "model": model.scores(y, model.predict(fitted["params"], xs)),
        "base": model.scores(y, [fitted["params"]["base"]] * len(y)),
    }
    opening = conn.execute(
        """
        INSERT INTO predict_seal_openings(split_id,sealed_range,model_version,result,role_code)
        VALUES (%s,daterange(%s,%s,'[]'),%s,%s,%s)
        RETURNING split_id,opened_at,model_version,result
    """,
        (split["id"], *bounds, fitted["version"], Jsonb(result), role),
    ).fetchone()
    _save(conn, "seal", config, {"n": len(y), "version": fitted["version"]})
    for route, label in (("model", "逻辑回归"), ("base", "历史平均")):
        for field, name in (("brier", "布里尔分数"), ("ece", "校准偏差")):
            _metric(conn, config, 12, f"封存20日{label}{name}", result[route][field], len(y))
    opening["matches_selection"] = True
    return opening


def destructive(conn, pool="first_plan", feature_set="title"):
    _writable(conn)
    split, config = _ready(conn, pool, feature_set)
    samples = _samples(conn, split, pool, feature_set, 20, delayed=True)
    samples = [s for s in samples if s["delayed"] is not None]
    train = [s for s in samples if s["segment"] == "train"]
    test = [s for s in samples if s["segment"] == "tune"]
    if not test:
        raise ValueError("两种取数方式需在同一批完整的20日验证样本上比较")
    x, y = _xy(train)
    tx, ty = _xy(test)
    clean = model.fit(x, y)
    original = model.scores(ty, model.predict(clean, tx))["brier"]
    dx, _ = _xy(train, "delayed")
    dtx, _ = _xy(test, "delayed")
    delayed = model.scores(ty, model.predict(model.fit(dx, y), dtx))["brier"]
    seed = 10612
    rng = np.random.default_rng(seed)
    noisy = model.fit(x, rng.permutation(y).tolist())
    shuffled = model.scores(rng.permutation(ty), model.predict(noisy, tx))["brier"]
    base = model.scores(ty, [clean["base"]] * len(ty))["brier"]
    tol = 0.01
    summary = {
        "n": len(test),
        "original": original,
        "delayed": delayed,
        "shuffled": shuffled,
        "base": base,
        "lag_conclusion": (
            "行情特征晚一天可用后分数改善，复核时点"
            if delayed < original
            else "行情特征晚一天可用后分数未改善"
        ),
        "shuffle_conclusion": (
            "打乱标签后仍优于基准超过0.01，复核打分流程"
            if shuffled < base - tol
            else "打乱标签后无超过0.01的基准优势"
        ),
        "seed": seed,
    }
    _save(conn, "checks", config, summary)
    for field, name in (
        ("original", "原始"),
        ("delayed", "特征推迟一天"),
        ("shuffled", "打乱标签"),
        ("base", "猜历史平均"),
    ):
        _metric(conn, config, 12, f"破坏性检验{name}布里尔分数", summary[field], len(test))
    return summary


def audit(conn, run_id, picked, role):
    _writable(conn)
    report = conn.execute(
        """
        SELECT id,config,summary FROM predict_runs WHERE kind='audit_report' AND id=%s
    """,
        (run_id,),
    ).fetchone()
    if not report:
        raise ValueError("审查报告不存在")
    selected = set(picked)
    if not selected <= {k for k, _ in REPORT_ITEMS}:
        raise ValueError("报告段落号无效")
    found = len(selected & REPORT_KEY)
    false = len(selected - REPORT_KEY)
    conn.execute(
        """
        INSERT INTO predict_audit_attempts(report_run_id,picked,found,planted,false_alarms,role_code)
        VALUES (%s,%s,%s,%s,%s,%s)
    """,
        (run_id, Jsonb(sorted(selected)), found, len(REPORT_KEY), false, role),
    )
    _metric(conn, report["config"], 12, "偷看未来找出几处", found, len(REPORT_KEY))
    return dict(
        run_id=run_id,
        picked=sorted(selected),
        found=found,
        planted=len(REPORT_KEY),
        false_alarms=false,
        **{k: report["summary"][k] for k in ("clean", "original", "delta", "n")},
    )


def dashboard(conn, pool="first_plan", feature_set="title"):
    _check_pool(pool)
    _check_feature_set(feature_set)
    split = _split(conn, pool, feature_set)
    view = {
        "split": split,
        "opening": None,
        "replay": [],
        "report": None,
        "checks": None,
        "runs": [],
        "audit": None,
    }
    if not split:
        return view
    config = _config(split, pool, feature_set, 20)
    for h in HORIZONS:
        row = _run(conn, "replay", {**config, "horizon": h})
        if row:
            view["replay"].append(row["summary"])
    report = _run(conn, "audit_report", config)
    if report:
        view["report"] = {**report["summary"], "run_id": report["id"]}
    check = _run(conn, "checks", config)
    view["checks"] = check["summary"] if check else None
    view["opening"] = conn.execute(
        """
        SELECT split_id,opened_at,model_version,result FROM predict_seal_openings
         WHERE split_id=%s AND (NOT app_is_replay() OR opened_at<=app_as_of())
    """,
        (split["id"],),
    ).fetchone()
    if view["opening"]:
        view["opening"]["matches_selection"] = view["opening"]["model_version"] == _version(config)
    view["runs"] = conn.execute(
        f"""
        SELECT id,kind,created_at,config->>'horizon' AS horizon FROM predict_runs
         WHERE config @> %s AND {VISIBLE} ORDER BY id DESC LIMIT 30
    """,
        (Jsonb({k: v for k, v in config.items() if k != "horizon"}),),
    ).fetchall()
    return view
