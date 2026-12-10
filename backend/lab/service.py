"""实验的业务逻辑：建一组实验、跑其中一次并留档、汇总一致率和成本、登记效果数字。"""

import json
import uuid
from decimal import Decimal
from statistics import mean, median

import psycopg
from psycopg.types.json import Json, Jsonb

from backend.buyback import FIELDS
from backend.common import db, effects, llm
from backend.extraction import ExtractionUnavailable, extract_announcement

from .capture import capture

KINDS = ("repeat", "burst", "spot")
PING = [{"role": "user", "content": "只回两个字：收到"}]
LIGHT = """
    id, batch_id, seq, announcement_id, prompt_version, dictionary_version, route, model, thinking,
    temperature, streamed, trace_id, status, http_status, error, input_tokens, cached_tokens,
    output_tokens, reasoning_tokens, cost_usd, ttft_ms, total_ms, verified, created_at
"""
INSERT = """
    INSERT INTO lab_runs (batch_id, seq, announcement_id, prompt_version, dictionary_version, route,
        model, thinking, temperature, streamed, trace_id, status, http_status, error, input_tokens,
        cached_tokens, output_tokens, reasoning_tokens, cost_usd, ttft_ms, total_ms, verified, answer, fields,
        evidence, problems, request_json, response_json)
    VALUES (%(batch_id)s, %(seq)s, %(announcement_id)s, %(prompt_version)s, %(dictionary_version)s,
        %(route)s, %(model)s, %(thinking)s, %(temperature)s, %(streamed)s, %(trace_id)s, %(status)s,
        %(http_status)s, %(error)s, %(input_tokens)s, %(cached_tokens)s, %(output_tokens)s, %(reasoning_tokens)s,
        %(cost_usd)s, %(ttft_ms)s, %(total_ms)s, %(verified)s, %(answer)s, %(fields)s, %(evidence)s,
        %(problems)s, %(request_json)s, %(response_json)s)
    ON CONFLICT (batch_id, seq) DO NOTHING RETURNING id
"""
RANDOM = """
    SELECT announcement_id, security_name, security_code, title FROM raw_announcements
    WHERE topic = 'share_buyback' AND sha256 IS NOT NULL AND NOT code_needs_review
      AND (NOT app_is_replay() OR available_at <= app_as_of())
    ORDER BY random() LIMIT %s
"""


class LabError(Exception):
    def __init__(self, status_code, detail):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def random_announcements(ctx, count):
    """随机抽几份有原件的回购公告。回放时只抽当时已经能看到的。"""
    with db.session(ctx) as conn:
        return conn.execute(RANDOM, (count,)).fetchall()


def create_batch(kind, params, *, role="research"):
    if kind not in KINDS:
        raise LabError(422, "实验类型只能是 repeat、burst 或 spot")
    batch_id = uuid.uuid4().hex
    with db.connect() as conn:
        conn.execute("INSERT INTO lab_batches (id, kind, params, role_code) VALUES (%s, %s, %s, %s)",
                     (batch_id, kind, Jsonb(params), role))
    return batch_id


def _batch(conn, batch_id):
    batch = conn.execute("SELECT id, kind, params, role_code, created_at FROM lab_batches WHERE id = %s",
                         (batch_id,)).fetchone()
    if batch is None:
        raise LabError(404, "找不到这组实验")
    return batch


def read_batch(batch_id):
    """一组实验连同已经跑完的各次（不带请求和返回的 JSON）和汇总。"""
    with db.connect() as conn:
        batch = _batch(conn, batch_id)
        runs = conn.execute(f"SELECT {LIGHT}, answer, fields, evidence, problems FROM lab_runs "
                            "WHERE batch_id = %s ORDER BY seq", (batch_id,)).fetchall()
        verdicts = _verdicts(conn, [run["id"] for run in runs]) if batch["kind"] == "spot" else {}
    return {**batch, "runs": runs, "summary": summarize(batch["kind"], runs, verdicts),
            "verdicts": verdicts}


def recent_batches(kind, limit=10):
    with db.connect() as conn:
        return conn.execute("""
            SELECT b.id, b.kind, b.params, b.created_at, count(r.id) AS runs
            FROM lab_batches b LEFT JOIN lab_runs r ON r.batch_id = b.id
            WHERE b.kind = %s GROUP BY b.id ORDER BY b.created_at DESC LIMIT %s
        """, (kind, limit)).fetchall()


def read_run(run_id):
    with db.connect() as conn:
        run = conn.execute(f"SELECT {LIGHT}, answer, fields, evidence, problems, request_json, "
                           "response_json FROM lab_runs WHERE id = %s", (run_id,)).fetchone()
    if run is None:
        raise LabError(404, "找不到这次调用")
    return run


def _verdicts(conn, run_ids):
    """抽查里每次调用每个字段的最新判定：{调用编号: {字段: right | wrong}}。"""
    if not run_ids:
        return {}
    rows = conn.execute("""
        SELECT DISTINCT ON (object_id, field) object_id, field, verdict FROM feedback
        WHERE object_type = 'buyback_run_field' AND object_id = ANY(%s)
        ORDER BY object_id, field, id DESC
    """, ([str(run_id) for run_id in run_ids],)).fetchall()
    result = {}
    for row in rows:
        result.setdefault(row["object_id"], {})[row["field"]] = row["verdict"]
    return result


def run_once(batch_id, seq, *, trace_id=None, as_of=None):
    """跑一组实验里的第 seq 次，留档并返回这一行。同一个 seq 跑过了就直接返回已有的。"""
    with db.connect() as conn:
        batch = _batch(conn, batch_id)
        done = conn.execute(f"SELECT {LIGHT}, fields, evidence, problems FROM lab_runs "
                            "WHERE batch_id = %s AND seq = %s", (batch_id, seq)).fetchone()
    if done:
        return done
    params, kind = batch["params"], batch["kind"]
    if not 1 <= seq <= int(params.get("n", 1)):
        raise LabError(422, f"这组实验一共 {params.get('n', 1)} 次，没有第 {seq} 次")
    row = {
        "batch_id": batch_id, "seq": seq, "announcement_id": None,
        "prompt_version": params.get("prompt_version"),
        "dictionary_version": params.get("dictionary_version"),
        "route": params.get("route") or "buyback", "model": None,
        "thinking": bool(params.get("thinking")), "temperature": params.get("temperature"),
        "streamed": bool(params.get("stream", True)), "trace_id": trace_id, "status": "ok",
        "http_status": None, "error": None, "input_tokens": None, "cached_tokens": None,
        "output_tokens": None,
        "reasoning_tokens": None, "cost_usd": None, "ttft_ms": None, "total_ms": None,
        "verified": None, "answer": None, "fields": None, "evidence": None, "problems": None,
    }
    result = None
    with capture() as records:
        try:
            if kind == "burst":
                result = llm.chat(PING, route=row["route"], purpose="rate_limit_demo", max_tokens=16,
                                  thinking=False, stream=row["streamed"], trace_id=trace_id, timeout=30)
            else:
                row["announcement_id"] = (params["announcement_ids"][seq - 1] if kind == "spot"
                                          else params["announcement_id"])
                result = extract_announcement(
                    row["announcement_id"], prompt_version=row["prompt_version"], route=row["route"],
                    save=bool(params.get("save")), trace_id=trace_id, purpose=f"lab_{kind}",
                    thinking=row["thinking"], temperature=row["temperature"], stream=row["streamed"],
                    as_of=as_of,
                    **({"dictionary_version": row["dictionary_version"]}
                       if row["dictionary_version"] else {}),
                )
        except ExtractionUnavailable as exc:
            row.update(status="unavailable", error=exc.detail)
        except llm.LLMError as exc:
            row.update(status=exc.status, error=str(exc.reason)[:1000])
    record = records[-1] if records else None
    if record and record["response"]:
        row["http_status"] = record["response"]["status"]
        row["model"] = record["response"]["headers"].get("x-litellm-model-name")
        row["cached_tokens"] = _cached_tokens(record["response"])
    if result is not None:
        for name in ("input_tokens", "output_tokens", "reasoning_tokens", "cost_usd", "ttft_ms",
                     "total_ms", "trace_id"):
            row[name] = getattr(result, name)
        row["model"] = result.model or row["model"]
        if kind != "burst":
            row.update(verified=result.verified, answer=result.raw, fields=result.rendered(),
                       evidence=result.evidence, problems=result.problems,
                       dictionary_version=getattr(result, "dictionary_version", row["dictionary_version"]))
    elif row["status"] != "unavailable":
        row["total_ms"] = _logged_ms(row["trace_id"])
    stored = {**row, "request_json": record and record["request"],
              "response_json": record and record["response"]}
    for name in ("answer", "fields", "evidence", "problems"):
        stored[name] = None if stored[name] is None else Jsonb(stored[name], dumps=_dumps)
    for name in ("request_json", "response_json"):  # json 类型，保留键的先后顺序
        stored[name] = None if stored[name] is None else Json(stored[name], dumps=_dumps)
    with db.connect() as conn:
        conn.execute(INSERT, stored)
        return conn.execute(f"SELECT {LIGHT}, fields, evidence, problems FROM lab_runs "
                            "WHERE batch_id = %s AND seq = %s", (batch_id, seq)).fetchone()


def _cached_tokens(response):
    """输入里命中了缓存的 token 数（网关按缓存价记账）；返回里没给就是 None。"""
    body = response.get("assembled") if response.get("stream") else response.get("body")
    try:
        cached = body["usage"]["prompt_tokens_details"]["cached_tokens"]
    except (KeyError, TypeError):
        return None
    return cached if type(cached) is int and cached >= 0 else None


def _dumps(value):
    return json.dumps(value, ensure_ascii=False, default=str)


def _logged_ms(trace_id):
    """调用失败时没有结果对象，耗时从 llm_calls 里取。"""
    if not trace_id:
        return None
    try:
        with db.connect() as conn:
            row = conn.execute("SELECT total_ms FROM llm_calls WHERE trace_id = %s ORDER BY id DESC LIMIT 1",
                               (trace_id,)).fetchone()
        return row and row["total_ms"]
    except psycopg.Error:
        return None


def _average(runs, name):
    values = [float(run[name]) for run in runs if run[name] is not None]
    return round(mean(values), 6) if values else None


def _median(runs, name):
    values = [run[name] for run in runs if run[name] is not None]
    return round(median(values)) if values else None


def consistency(runs):
    """几次成功的调用里，模型对每个字段给的值是不是完全一样（不看页码和原句）。"""
    answers = [run["answer"] for run in runs if run["status"] == "ok" and isinstance(run["answer"], dict)]
    fields = []
    for name in FIELDS:
        values = []
        for answer in answers:
            item = answer.get(name)
            values.append(item.get("value") if isinstance(item, dict) else item)
        same = len({json.dumps(value, ensure_ascii=False, sort_keys=True) for value in values}) <= 1
        fields.append({"field": name, "values": values, "same": same})
    comparable = len(answers) >= 2
    same = sum(item["same"] for item in fields)
    return {"compared_runs": len(answers), "total": len(FIELDS), "same": same if comparable else None,
            "ratio": round(same / len(FIELDS), 4) if comparable else None, "fields": fields}


def summarize(kind, runs, verdicts=None):
    ok = [run for run in runs if run["status"] == "ok"]
    summary = {
        "done": len(runs), "ok": len(ok),
        "input_tokens": _average(ok, "input_tokens"), "output_tokens": _average(ok, "output_tokens"),
        "cached_tokens": _average(ok, "cached_tokens"),
        "reasoning_tokens": _average(ok, "reasoning_tokens"), "cost_usd": _average(ok, "cost_usd"),
        "ttft_ms": _median(ok, "ttft_ms"), "total_ms": _median(ok, "total_ms"),
        "total_ms_avg": _average(ok, "total_ms"),
        "statuses": [{"seq": run["seq"], "http_status": run["http_status"], "status": run["status"]}
                     for run in runs],
    }
    if kind == "repeat":
        summary["consistency"] = consistency(runs)
    if kind == "spot":
        evidence = [item for run in ok for item in (run["evidence"] or {}).values() if item]
        judged = [verdict for run in ok for verdict in (verdicts or {}).get(str(run["id"]), {}).values()]
        summary.update(
            verified=sum(bool(run["verified"]) for run in ok),
            filled=len(evidence), filled_verified=sum(bool(item.get("verified")) for item in evidence),
            cells=len(ok) * len(FIELDS), judged=len(judged),
            right=sum(verdict == "right" for verdict in judged),
            wrong=sum(verdict == "wrong" for verdict in judged),
        )
    return summary


def record_effects(batch_id):
    """把一组实验的数登记进 effect_metrics：连跑算第 1 课，抽查算第 2 课。返回登记了哪些。"""
    batch = read_batch(batch_id)
    summary, params, kind = batch["summary"], batch["params"], batch["kind"]
    if not summary["ok"]:
        raise LabError(409, "这一组还没有成功的调用，没有数可登记")
    thinking = "思考开" if params.get("thinking") else "思考关"
    version = f"{params.get('prompt_version')}/{params.get('route')}/{thinking}"
    used = params.get("dictionary_version") or next(
        (run["dictionary_version"] for run in batch["runs"] if run["dictionary_version"]), None)
    if used and used != "v0":
        version += f"/字典 {used}"
    common = {"version": version, "sample_size": summary["ok"]}
    rows = []

    def put(metric, value, unit, **extra):
        if value is None:
            return
        value = float(value) if isinstance(value, Decimal) else value
        effects.record("extract", metric, value, unit=unit, **{**common, **extra})
        rows.append({"metric": metric, "value": value, "unit": unit})

    if kind == "repeat":
        common["lesson"] = 1
        put("单次输入 token", summary["input_tokens"], "个")
        put("单次输出 token", summary["output_tokens"], "个")
        put("单次思考 token", summary["reasoning_tokens"], "个")
        put("单次首字延迟", summary["ttft_ms"], "毫秒")
        put("单次总耗时", summary["total_ms"], "毫秒")
        put("单次费用", summary["cost_usd"], "美元/份")
        ratio = summary["consistency"]["ratio"]
        put("连跑字段完全一致的比例", None if ratio is None else round(ratio * 100, 1), "%",
            note=f"同一份公告连跑 {summary['consistency']['compared_runs']} 次")
    elif kind == "spot":
        common["lesson"] = 2
        put("原句核对通过率", round(100 * summary["verified"] / summary["ok"], 1), "%",
            note="整份所有字段都通过程序核对的份数占比")
        if summary["filled"]:
            put("字段核对通过率", round(100 * summary["filled_verified"] / summary["filled"], 1), "%",
                note="有值的字段里通过程序核对的占比", sample_size=summary["filled"])
        if summary["judged"]:
            put("抽查字段正确率", round(100 * summary["right"] / summary["judged"], 1), "%",
                note=f"人工判了 {summary['judged']} 格，共 {summary['cells']} 格",
                sample_size=summary["judged"])
        put("单份耗时", None if summary["total_ms_avg"] is None else round(summary["total_ms_avg"] / 1000, 2), "秒")
        put("单份费用", summary["cost_usd"], "美元/份")
    else:
        raise LabError(422, "限流演示没有要登记的效果数字")
    return rows
