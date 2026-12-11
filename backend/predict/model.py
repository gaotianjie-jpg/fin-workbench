"""按预测时点构造特征，用带 L2 正则的逻辑回归输出概率。"""

import math
from datetime import timedelta

import numpy as np

from backend.catalog.rules import SHANGHAI
from backend.predict.market import Market
from backend.predict.titles import stage_of


def scores(outcomes, probabilities):
    y, p = np.asarray(outcomes, dtype=float), np.asarray(probabilities, dtype=float)
    if y.shape != p.shape or y.ndim != 1 or not np.all(np.isin(y, [0, 1])):
        raise ValueError("结果必须逐条对应每个概率，且为0或1")
    if not np.all(np.isfinite(p) & (p >= 0) & (p <= 1)):
        raise ValueError("概率必须是0到1之间的有限数")
    bins = []
    err = 0.0
    bucket = np.minimum((p * 10).astype(int), 9)
    for i in range(10):
        mask = bucket == i
        count = int(mask.sum())
        forecast = float(p[mask].mean()) if count else None
        actual = float(y[mask].mean()) if count else None
        if count:
            err += count * abs(forecast - actual)
        bins.append(
            {
                "low": i / 10,
                "high": (i + 1) / 10,
                "n": count,
                "forecast": forecast,
                "actual": actual,
            }
        )
    return {
        "n": len(y),
        "brier": float(np.mean((p - y) ** 2)) if len(y) else None,
        "ece": err / len(y) if len(y) else None,
        "bins": bins,
    }


def feature_row(market, event, *, lag=0, extraction=None):
    """当日16:30之前的预测看不到当日行情；训练、回放和实时共用同一入口。"""
    code, moment = event["security_code"], event["available_at"]
    bars = market.bars.get(code, {})
    day = market.prior_date(moment, lag)
    last = bars.get(day)
    if not last or last.close <= 0:
        return None
    features = {
        "阶段/" + stage_of(event["title"]): 1.0,
        "行业/" + last.industry: 1.0,
        "成交额对数": math.log1p(last.turnover),
    }
    for width in (5, 20):
        past = bars.get(market.prior_date(moment, lag + width))
        index_old = market.indices.get((last.industry, market.prior_date(moment, lag + width)))
        index_new = market.indices.get((last.industry, day))
        if past and past.close > 0 and index_old and index_new:
            features[f"{width}日相对涨跌"] = float(last.close / past.close - index_new / index_old)
        else:
            features[f"{width}日行情缺失"] = 1.0
    if extraction is not None:
        for field in ("amount_lower", "amount_upper", "repurchased_amount"):
            value = extraction.get(field)
            if value is not None and last.turnover > 0:
                features[field + "/相对成交额"] = math.log1p(value / last.turnover)
            else:
                features[field + "/缺失"] = 1.0
        if extraction.get("stage"):
            features["披露阶段/" + extraction["stage"]] = 1.0
    return features


def _matrix(rows, columns):
    return np.asarray([[row.get(key, 0) for key in columns] for row in rows], dtype=float)


def fit(rows, outcomes, penalty=1.0, *, scale_rows=None):
    """均值、方差、类别词表只在本次训练集估计。scale_rows 仅供带漏洞的教学报告。"""
    if not rows or len(set(outcomes)) < 2:
        raise ValueError("训练集需要至少一条跑赢和一条未跑赢的已到期事件")
    cols = sorted({k for row in rows for k in row})
    x = _matrix(rows, cols)
    scaler_data = x if scale_rows is None else _matrix(scale_rows, cols)
    means = scaler_data.mean(axis=0)
    scales = scaler_data.std(axis=0)
    scales[scales < 1e-9] = 1.0
    design = np.column_stack([np.ones(len(x)), (x - means) / scales])
    y = np.asarray(outcomes)
    coef = np.zeros(design.shape[1])
    regularizer = np.diag([0.0, *([penalty] * len(cols))])
    # 牛顿迭代求解带正则的二分类交叉熵，截断指数防止溢出。
    for _ in range(35):
        p = sigmoid(design @ coef)
        curvature = (design.T * (p * (1 - p))) @ design + regularizer
        step = np.linalg.solve(curvature, design.T @ (p - y) + regularizer @ coef)
        coef -= step
        if np.max(np.abs(step)) < 1e-8:
            break
    return {
        "columns": cols,
        "means": means.tolist(),
        "scales": scales.tolist(),
        "coef": coef.tolist(),
        "base": float(y.mean()),
        "penalty": penalty,
    }


def sigmoid(value):
    return 1 / (1 + np.exp(-np.clip(value, -35, 35)))


def predict(params, rows):
    if not rows:
        return []
    x = (_matrix(rows, params["columns"]) - params["means"]) / params["scales"]
    return sigmoid(params["coef"][0] + x @ params["coef"][1:]).tolist()


def extraction_for(conn, event):
    return conn.execute(
        """SELECT stage,amount_lower,amount_upper,repurchased_amount
             FROM fn_buyback_events_as_of(LEAST(%s,app_as_of())) WHERE announcement_id=%s
             ORDER BY revision DESC,id DESC LIMIT 1""",
        (event["available_at"], event["announcement_id"]),
    ).fetchone()


def live_probabilities(conn, announcement_id, *, pool="first_plan", feature_set="title"):
    event = conn.execute(
        """SELECT announcement_id,security_code,title,available_at FROM raw_announcements
             WHERE announcement_id=%s AND available_at<app_as_of() AND topic='share_buyback'""",
        (announcement_id,),
    ).fetchone()
    if not event:
        raise ValueError("公告尚不可用")
    if announcement_id.startswith("demo06-") != (pool == "demo"):
        raise ValueError("演练公告与正式模型分开")
    moment = event["available_at"]
    day = moment.astimezone(SHANGHAI).date()
    market = Market.load(conn, [event["security_code"]], start=day - timedelta(days=60), end=day)
    extra = extraction_for(conn, event) if feature_set == "extract" else None
    if feature_set == "extract" and extra is None:
        raise ValueError("预测时点缺少已核对的抽取字段")
    features = feature_row(market, event, extraction=extra)
    if features is None:
        raise ValueError("缺预测时点之前的个股和行业行情")
    rows = conn.execute(
        """SELECT DISTINCT ON(horizon_days) horizon_days,version,params FROM predict_models
             WHERE kind='lr' AND pool=%s AND feature_set=%s AND train_to<%s
               AND (NOT app_is_replay() OR created_at<=app_as_of())
             ORDER BY horizon_days,created_at DESC,id DESC""",
        (pool, feature_set, day),
    ).fetchall()
    if len(rows) != 3:
        raise ValueError("尚无三个期限均可在预测前使用的模型，先完成课前批处理")
    return {
        r["horizon_days"]: {
            "probability": predict(r["params"], [features])[0],
            "base_probability": r["params"]["base"],
            "model_version": r["version"],
        }
        for r in rows
    }
