"""打分：抽得准、抽得全、F1；每个错格归到一种错；按学员定的分级清单数各级错误条数。

判定规则（第 3 课拍的板）：只比值。金额换算成元后相等、日期年月日相等、文本去空白后完全相同才算对。
答案空、模型也空的格不计入；答案空而模型填了算"填错"；答案有而模型空算"漏抽"；
两边都有但不一样，既算填错也算漏抽。原句和页码不进 F1，由程序核对单独报通过率。
"""

from decimal import Decimal

from backend.buyback import FIELDS, MONEY_FIELDS

from .normalize import FIELD_LABELS, NUMBER_FIELDS, Invalid, normalize_all, shown
from .util import connection

LEVELS = ("fatal", "serious", "minor", "ignore")
LEVEL_LABELS = {"fatal": "致命", "serious": "严重", "minor": "一般", "ignore": "不计"}
WEIGHTS = {"fatal": 10, "serious": 3, "minor": 1, "ignore": 0}
# 每种错：代号、名称、一句大白话、建议的级别、归到第 5 课错例分类页的哪一类、程序能不能自动数出来。
ERROR_KINDS = (
    ("fabricated", "编出原文没有的数", "填的金额或价格在整份原件里找不到", "fatal", "值错", True),
    ("magnitude", "金额单位或数量级错", "和答案正好差 10 倍、1 万倍这样的整数量级，多半是单位或零抄错了", "fatal", "单位或数量级错", True),
    ("stage_swap", "终止和完成互相记错", "终止的回购记成完成，或者反过来", "fatal", "选项错", True),
    ("cross_round", "串了别家公司或别一轮回购", "数是真的，但不是这家公司这一轮的。程序数不出来，靠评委和点错发现", "fatal", "值错", False),
    ("zero_for_missing", "把没写的填成 0", "原文没写这个金额，模型填了 0", "serious", "多抽", True),
    ("bounds_swapped", "金额上下限填反", "下限填了上限的数，上限填了下限的数", "serious", "抄错地方", True),
    ("wrong_place", "抄错地方", "数在原文里有，但不是这一格要的，例如把方案上限填进已回购金额", "serious", "抄错地方", True),
    ("missed_number", "金额、价格或日期漏抽", "原文写了，模型留空", "serious", "漏抽", True),
    ("extra_number", "原文没写的金额或日期却填了", "这一格答案是空的，模型填了一个原文里别处的数", "serious", "多抽", True),
    ("value_wrong", "数值不对（其他情形）", "金额或价格和答案不一样，又不属于上面几种", "serious", "值错", True),
    ("date_wrong", "首次预案日取错", "取成了公告日、股东大会日或别的日期", "serious", "值错", True),
    ("stage_wrong", "阶段判错或漏判", "阶段和答案不一样（终止和完成互换的另算）", "serious", "选项错", True),
    ("missed_text", "用途或资金来源漏抽", "原文写了，模型留空", "minor", "漏抽", True),
    ("text_wrong", "用途或资金来源和答案不一致", "选的选项或抄的词和答案不同", "minor", "选项错", True),
    ("extra_text", "原文没写的阶段、用途或资金来源却填了", "这一格答案是空的，模型填了", "minor", "多抽", True),
    ("format_invalid", "金额或日期写法不合规", "例如写成“1,870 万”不带“元”，程序换算不了", "minor", "原句对不上", True),
    ("quote_unverified", "原句对不上", "给的原句在那一页找不到，或者值不在原句里", "minor", "原句对不上", True),
    ("page_wrong", "页码错", "原句是对的，但在别的页", "minor", "页码错", True),
)
KIND = {key: {"key": key, "label": label, "explain": explain, "default": default, "type": kind_type,
              "auto": auto}
        for key, label, explain, default, kind_type, auto in ERROR_KINDS}
TYPES = ("漏抽", "多抽", "值错", "单位或数量级错", "抄错地方", "选项错", "原句对不上", "页码错")
EXPLAIN = {
    "precision": "抽得准（精确率）：模型填了值的格里，填对的占多少。",
    "recall": "抽得全（召回率）：答案里有值的格里，模型填对的占多少。",
    "f1": "F1：抽得准和抽得全的调和平均，两个里有一个低，它就被拉低。",
}


def read_levels(conn=None):
    """当前的错误分级清单。学员还没定过时给建议的级别（version 为 0）。"""
    with connection(conn) as c:
        rows = c.execute("""
            SELECT error_key, level, note, list_version, created_at FROM eval_error_levels
            WHERE list_version = (SELECT max(list_version) FROM eval_error_levels)
        """).fetchall()
    saved = {row["error_key"]: row for row in rows}
    items = [{**kind, "level": saved[key]["level"] if key in saved else kind["default"],
              "note": saved[key]["note"] if key in saved else None} for key, kind in KIND.items()]
    return {"version": rows[0]["list_version"] if rows else 0,
            "saved_at": rows[0]["created_at"] if rows else None, "items": items,
            "levels": [{"key": key, "label": LEVEL_LABELS[key], "weight": WEIGHTS[key]} for key in LEVELS]}


def level_map(conn=None):
    return {item["key"]: item["level"] for item in read_levels(conn)["items"]}


def save_levels(items, *, role="research", conn=None):
    """把整张清单存成一个新版本。items: [{key, level, note}]，没给的种类沿用当前级别。"""
    current = read_levels(conn)
    merged = {item["key"]: {"level": item["level"], "note": item["note"]} for item in current["items"]}
    for item in items:
        if item["key"] not in KIND:
            raise ValueError(f"没有这种错误：{item['key']}")
        if item["level"] not in LEVELS:
            raise ValueError(f"级别只能是 {'、'.join(LEVELS)}")
        merged[item["key"]] = {"level": item["level"], "note": (item.get("note") or "").strip() or None}
    version = current["version"] + 1
    with connection(conn) as c, c.cursor() as cursor:
        cursor.executemany("""
            INSERT INTO eval_error_levels (list_version, error_key, level, note, role_code)
            VALUES (%s, %s, %s, %s, %s)
        """, [(version, key, value["level"], value["note"], role) for key, value in merged.items()])
    return read_levels(conn)


def _stage_end(value):
    text = str(value)
    if "终止" in text:
        return "termination"
    if any(word in text for word in ("实施结果", "完成", "完毕", "届满")):
        return "completion"
    return None


def _power_of_ten(a, b):
    if not isinstance(a, Decimal) or not isinstance(b, Decimal) or a <= 0 or b <= 0 or a == b:
        return False
    ratio = a / b if a > b else b / a
    whole = format(ratio.to_integral_value(), "f")
    return ratio == ratio.to_integral_value() and whole[0] == "1" and set(whole[1:]) <= {"0"}


def classify(field, gold, pred, golds, preds, info=None):
    """一个错格归哪一种错。gold、pred 是归一化后的值（None 表示空），两者相等时返回 None。"""
    in_doc = (info or {}).get("in_doc")
    money = field in MONEY_FIELDS
    if pred is None:
        if gold is None:
            return None
        if field in NUMBER_FIELDS:
            return "missed_number"
        return "stage_wrong" if field == "stage" else "missed_text"
    if isinstance(pred, Invalid):
        return "format_invalid"
    if gold is None:
        if money and pred == 0:
            return "zero_for_missing"
        if money and in_doc is False:
            return "fabricated"
        return "extra_number" if field in NUMBER_FIELDS else "extra_text"
    if isinstance(gold, Invalid) or gold == pred:
        return None if gold == pred else "value_wrong"
    if money:
        low, high = "amount_lower", "amount_upper"
        if field in (low, high) and preds.get(low) == golds.get(high) is not None \
                and preds.get(high) == golds.get(low) is not None:
            return "bounds_swapped"
        if any(pred == golds.get(other) for other in MONEY_FIELDS if other != field):
            return "wrong_place"
        if _power_of_ten(pred, gold):
            return "magnitude"
        return "fabricated" if in_doc is False else "value_wrong"
    if field == "first_plan_date":
        return "date_wrong"
    if field == "stage":
        ends = {_stage_end(gold), _stage_end(pred)}
        return "stage_swap" if ends == {"termination", "completion"} else "stage_wrong"
    return "text_wrong"


def verify_kind(cell, info=None):
    """程序核对没过的格归哪一种：页码错、写法不合规，还是原句对不上。核对过了返回 None。"""
    if not isinstance(cell, dict) or cell.get("verified") is not False:
        return None
    reason = str(cell.get("reason") or "")
    if "指定页" in reason and (info or {}).get("quote_pages"):
        return "page_wrong"
    if any(word in reason for word in ("格式", "单位", "有效日期", "明确的年月日", "带单位")):
        return "format_invalid"
    return "quote_unverified"


def _counts():
    return {"tp": 0, "fp": 0, "fn": 0, "tn": 0}


def _rates(counts):
    tp, fp, fn = counts["tp"], counts["fp"], counts["fn"]
    precision = tp / (tp + fp) if tp + fp else None
    recall = tp / (tp + fn) if tp + fn else None
    f1 = 2 * precision * recall / (precision + recall) if precision and recall else \
        (0.0 if (tp + fp + fn) else None)
    return {**counts, "precision": precision, "recall": recall, "f1": f1}


def score(predictions, answers):
    """逐格比对。predictions: {公告: {"cells": 证据或 None, "detail": 旁证}}；answers: {公告: 格子}。

    只算两边都有的公告；模型那边整份失败的（cells 为 None）按八格全空算。
    返回 {docs, overall, fields, errors}，errors 是每个错一条（同一格可以既值错又原句对不上）。
    """
    overall, fields, errors = _counts(), {name: _counts() for name in FIELDS}, []
    docs = sorted(set(predictions) & set(answers))
    for announcement_id in docs:
        prediction = predictions[announcement_id]
        cells, detail = prediction.get("cells") or {}, prediction.get("detail") or {}
        golds, preds = normalize_all(answers[announcement_id]), normalize_all(cells)
        for name in FIELDS:
            gold, pred = golds[name], preds[name]
            kind = classify(name, gold, pred, golds, preds, detail.get(name))
            if kind is None:
                outcome = "tn" if gold is None else "tp"
                overall[outcome] += 1
                fields[name][outcome] += 1
            else:
                for outcome in (["fp"] if pred is not None else []) + (["fn"] if gold is not None else []):
                    overall[outcome] += 1
                    fields[name][outcome] += 1
            checked = verify_kind(cells.get(name), detail.get(name))
            for found in dict.fromkeys(item for item in (kind, checked) if item):
                errors.append({
                    "announcement_id": announcement_id, "field": name, "kind": found,
                    "type": KIND[found]["type"], "gold": shown(gold), "pred": shown(pred),
                    "gold_cell": answers[announcement_id].get(name), "pred_cell": cells.get(name),
                })
    return {"docs": len(docs), "overall": _rates(overall),
            "fields": {name: _rates(counts) for name, counts in fields.items()}, "errors": errors}


def severity(errors, levels):
    """按分级清单数各级错误条数，并折成每 100 份公告的加权错误分。"""
    counts = dict.fromkeys(("fatal", "serious", "minor"), 0)
    for error in errors:
        level = levels.get(error["kind"], KIND[error["kind"]]["default"])
        if level in counts:
            counts[level] += 1
    return counts


def weighted(counts, docs):
    if not docs:
        return None
    return round(100 * sum(WEIGHTS[level] * count for level, count in counts.items()) / docs, 1)


ITEMS = """
    SELECT announcement_id, status, verified, evidence, detail, cost_usd, ttft_ms, total_ms
    FROM eval_run_items WHERE run_id = %s AND status IN ('ok', 'failed')
"""


def run_predictions(run_id, conn=None):
    with connection(conn) as c:
        rows = c.execute(ITEMS, (run_id,)).fetchall()
    return {row["announcement_id"]: {"cells": row["evidence"] if row["status"] == "ok" else None,
                                     "detail": row["detail"], "status": row["status"],
                                     "verified": row["verified"]} for row in rows}


def evaluate(predictions, answers, levels):
    """一次运行对一套答案的成绩：分数、各种错的条数、各级错误条数、核对通过率。不含原文片段。"""
    result = score(predictions, answers)
    kinds, by_field = {}, {}
    for error in result["errors"]:
        kinds[error["kind"]] = kinds.get(error["kind"], 0) + 1
        key = f"{error['field']}|{error['kind']}"
        by_field[key] = by_field.get(key, 0) + 1
    scored = [predictions[key] for key in predictions if key in answers]
    ok = [item for item in scored if item["status"] == "ok"]
    filled = [cell for item in ok for cell in (item["cells"] or {}).values() if isinstance(cell, dict)]
    counts = severity(result["errors"], levels)
    return {
        "docs": result["docs"], "overall": result["overall"], "fields": result["fields"],
        "kinds": kinds, "field_kinds": by_field, "levels": counts,
        "weighted": weighted(counts, result["docs"]),
        "failed_docs": len(scored) - len(ok),
        "verify_rate": sum(bool(item["verified"]) for item in ok) / len(ok) if ok else None,
        "cell_verify_rate": sum(cell.get("verified") is True for cell in filled) / len(filled)
        if filled else None,
    }


def silver_answers(split="daily", conn=None):
    with connection(conn) as c:
        rows = c.execute("SELECT announcement_id, fields FROM eval_silver WHERE split = %s",
                         (split,)).fetchall()
    return {row["announcement_id"]: row["fields"] for row in rows}


def yearly_volume(conn=None):
    """最近一年标题带回购的公告份数，算"一年的账"用。"""
    with connection(conn) as c:
        row = c.execute("""
            SELECT count(*) AS n FROM raw_announcements
            WHERE topic = 'share_buyback'
              AND announced_at > (SELECT max(announced_at) FROM raw_announcements) - interval '365 days'
        """).fetchone()
    return row["n"]


def field_rows(evaluated):
    """给页面用：逐字段一行，最后一行是总体。"""
    if not evaluated:
        return []
    rows = [{"field": name, "label": FIELD_LABELS[name], **evaluated["fields"][name]} for name in FIELDS]
    return [*rows, {"field": "", "label": "总体", **evaluated["overall"]}]

