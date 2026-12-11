"""批量运行器：对一批公告用同一版提示词、同一条路由逐份抽取，结果逐份存库。

- 并发有上限（concurrency），单份失败只记在那一份上，不影响整批。
- 遇到 429 全体停一停再继续（指数退避）；是预算用尽就整批停下，等补了额度再续跑。
- 每次运行有编号。中断后用同一个编号续跑，只补没成功的那些份。
- 跑之前能按已有样本估出总费用和时间（estimate）。
以后全量抽 6 万份也用它：python -m backend.evals extract-batch --set all --save。
"""

import logging
import random
import re
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field

from psycopg.types.json import Jsonb

from backend import extraction
from backend.buyback import FIELDS
from backend.common import db, llm, prompts
from backend.extraction import ExtractionUnavailable, OriginalUnavailable
from backend.extraction import dictionary as dictionaries

from . import variants

log = logging.getLogger(__name__)
PURPOSE = "eval_extract"
PROMPT_NAME = "buyback_extract"
RATE_LIMIT_ATTEMPTS = 8  # 同一份连续被限流这么多次就先记失败，留给续跑
BREAKER = 20  # 连着这么多份都失败，多半是网关或盘出了问题，整批停下

SAMPLE_BY_HASH = """
    SELECT announcement_id FROM raw_announcements
    WHERE topic = 'share_buyback' AND sha256 IS NOT NULL AND NOT code_needs_review
    ORDER BY md5(announcement_id) LIMIT %s
"""
SET_ITEMS = "SELECT announcement_id FROM eval_set_items WHERE set_name = %s ORDER BY ordinal LIMIT %s"
SILVER = "SELECT announcement_id FROM eval_silver WHERE split = ANY(%s) ORDER BY md5(announcement_id)"


class BudgetExhausted(Exception):
    """网关说预算用完了。退避没有用，整批停下。"""


def resolve_sample(spec, conn):
    """把样本集的写法变成公告编号列表。

    gold 金标；silver 日常那份银标；silver-holdout 留出那份；silver-all 两份都要；
    一个数字 N 表示按编号散列序取前 N 份有原件的回购公告；all 表示全部；
    ids:编号,编号 直接点名；其余当作 eval_sets 里的集合名，可以写成 pool:100 只取前 100 份。
    """
    spec = str(spec).strip()
    if spec.startswith("ids:"):
        return [part for part in spec[4:].split(",") if part]
    if spec.isdigit() or spec == "all":
        limit = int(spec) if spec.isdigit() else None
        return [row["announcement_id"] for row in conn.execute(SAMPLE_BY_HASH, (limit,))]
    splits = {"silver": ["daily"], "silver-holdout": ["holdout"], "silver-all": ["daily", "holdout"]}
    if spec in splits:
        return [row["announcement_id"] for row in conn.execute(SILVER, (splits[spec],))]
    name, _, limit = spec.partition(":")
    ids = [row["announcement_id"] for row in conn.execute(SET_ITEMS, (name, int(limit) if limit else None))]
    if not ids:
        raise ValueError(f"样本集 {spec} 是空的或者不存在")
    return ids


@dataclass
class RunSpec:
    sample_set: str
    prompt_version: str
    route: str
    ids: list = field(default_factory=list)
    thinking: bool = False
    dict_version: str = ""
    variant: str = ""  # 换个说法问时用的变体名，见 variants.py
    kind: str = "extract"
    label: str = ""
    group_id: str | None = None
    concurrency: int = 4
    save: bool = False  # 核对全过的是否写进 pit_buyback_events（全量抽取时开）
    purpose: str = PURPOSE
    temperature: float | None = None


def create_run(spec: RunSpec, conn=None):
    """登记一次运行并把要跑的公告排好队，返回运行编号。"""
    prompts.get(PROMPT_NAME, spec.prompt_version)  # 版本不存在或还是占位，现在就报错
    if spec.dict_version:
        dictionaries.get(spec.dict_version)  # 字典版本不存在，现在就报错

    def run(c):
        ids = spec.ids or resolve_sample(spec.sample_set, c)
        ids = list(dict.fromkeys(ids))
        params = {"save": spec.save, "purpose": spec.purpose, "temperature": spec.temperature}
        run_id = c.execute("""
            INSERT INTO eval_runs (kind, label, group_id, sample_set, prompt_version, route, thinking,
                                   dict_version, variant, concurrency, total, params)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id
        """, (spec.kind, spec.label, spec.group_id, spec.sample_set, spec.prompt_version, spec.route,
              spec.thinking, spec.dict_version, spec.variant, spec.concurrency, len(ids),
              Jsonb(params))).fetchone()["id"]
        with c.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO eval_run_items (run_id, announcement_id) VALUES (%s, %s)",
                [(run_id, announcement_id) for announcement_id in ids])
        return run_id

    if conn is not None:
        return run(conn)
    with db.connect() as own:
        return run(own)


def add_items(run_id, ids, conn=None):
    """给已有的运行追加要跑的公告（银标一批一批往下抽时用）。已在队里的跳过，返回新加了几份。"""
    def add(c):
        with c.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO eval_run_items (run_id, announcement_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                [(run_id, announcement_id) for announcement_id in ids])
        total = c.execute("SELECT count(*) AS n FROM eval_run_items WHERE run_id = %s", (run_id,)).fetchone()["n"]
        before = c.execute("UPDATE eval_runs SET total = %s WHERE id = %s RETURNING total", (total, run_id))
        return before.fetchone()["total"]

    if conn is not None:
        return add(conn)
    with db.connect() as own:
        return add(own)


def find_run(group_id, label):
    """同一组里同一个标签的运行只建一次，续跑时找回来。"""
    with db.connect() as conn:
        row = conn.execute(
            "SELECT id FROM eval_runs WHERE group_id = %s AND label = %s ORDER BY id DESC LIMIT 1",
            (group_id, label)).fetchone()
    return row["id"] if row else None


def load_run(run_id):
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM eval_runs WHERE id = %s", (run_id,)).fetchone()
    if row is None:
        raise ValueError(f"没有编号为 {run_id} 的运行")
    return row


class _Gate:
    """全体工人共用的限流闸：有人吃到 429，大家一起等到同一个时刻再发。"""

    def __init__(self, sleep=time.sleep, base=2.0, ceiling=60.0):
        self.lock = threading.Lock()
        self.resume_at = 0.0
        self.sleep, self.base, self.ceiling = sleep, base, ceiling
        self.hits = 0

    def wait(self):
        while True:
            pause = self.resume_at - time.monotonic()
            if pause <= 0:
                return
            self.sleep(min(pause, 1.0))

    def limited(self, attempt):
        with self.lock:
            self.hits += 1
            pause = min(self.ceiling, self.base * 2 ** (attempt - 1)) * (0.75 + random.random() / 2)
            self.resume_at = max(self.resume_at, time.monotonic() + pause)


def _squeeze(text):
    return "".join(str(text).split())


def _detail(announcement_id, evidence):
    """逐格补两个旁证：值在整份原件里找不找得到；原句不在所报的页时，实际在哪一页。"""
    try:
        pages = extraction.announcement_pages(announcement_id)
    except OriginalUnavailable:
        return {}
    squeezed = [_squeeze(page) for page in pages]
    whole = "".join(squeezed)
    detail = {}
    for name in FIELDS:
        cell = (evidence or {}).get(name)
        if not isinstance(cell, dict) or not isinstance(cell.get("value"), str):
            continue
        value, quote = _squeeze(cell["value"]), _squeeze(cell.get("quote") or "")
        # 前面紧挨着数字、小数点或千分位逗号的不算：“25亿元”出现在“1.25亿元”里不等于原文有这个数。
        info = {"in_doc": bool(value) and re.search(r"(?<![0-9.,，])" + re.escape(value), whole) is not None}
        if quote and not cell.get("verified"):
            found = [index + 1 for index, page in enumerate(squeezed) if quote in page]
            info["quote_pages"] = found[:5]
        detail[name] = info
    return detail


def _extract(run, announcement_id, body):
    """调抽取服务抽一份。变体运行（换个说法问）自己读页、带着改过的提示词去抽。"""
    options = {
        "prompt_version": run["prompt_version"], "route": run["route"],
        "save": bool(run["params"].get("save")), "purpose": run["params"].get("purpose") or PURPOSE,
        "thinking": run["thinking"], "temperature": run["params"].get("temperature"),
        "stream": True,  # 流式才量得到首字延迟
    }
    # 字段字典：运行指定了版本就用它，没指定就用这版提示词配的那一版（抽取服务自己的规矩）。
    if body is None:
        return extraction.extract_announcement(announcement_id, dictionary_version=run["dict_version"] or None,
                                               **options)
    pages = extraction.announcement_pages(announcement_id)
    options["save"] = False
    dictionary = dictionaries.get(run["dict_version"]) if run["dict_version"] \
        else dictionaries.for_prompt(run["prompt_version"])
    return extraction.extract_pages(pages, body, announcement_id=announcement_id, dictionary=dictionary,
                                    **options)


def process_one(run, announcement_id, gate, body=None, max_attempts=3):
    """抽一份，返回要写进 eval_run_items 的一行。除了预算用尽，什么错都不往外抛。"""
    attempts = limited = 0
    while True:
        gate.wait()
        attempts += 1
        try:
            result = _extract(run, announcement_id, body)
        except (ExtractionUnavailable, OriginalUnavailable, dictionaries.DictionaryUnavailable) as exc:
            return {"status": "unavailable", "error": exc.detail, "attempts": attempts}
        except llm.LLMRateLimited as exc:
            if "budget" in str(exc.reason).lower():
                raise BudgetExhausted(str(exc.reason)) from exc
            limited += 1
            if limited >= RATE_LIMIT_ATTEMPTS:
                return {"status": "failed", "error": f"连续 {limited} 次被限流", "attempts": attempts}
            gate.limited(limited)
            continue
        except llm.LLMNotConfigured as exc:
            raise BudgetExhausted(exc.detail) from exc
        except llm.LLMError as exc:
            if attempts >= max_attempts:
                return {"status": "failed", "error": f"{exc.detail}：{exc.reason}"[:500],
                        "attempts": attempts}
            gate.sleep(min(8.0, 1.5 * attempts))
            continue
        except Exception as exc:
            log.exception("抽取 %s 时出错", announcement_id)
            return {"status": "failed", "error": f"{type(exc).__name__}: {exc}"[:500],
                    "attempts": attempts}
        return {
            "status": "ok", "attempts": attempts, "error": None, "verified": result.verified,
            "raw_verified": result.raw_verified, "fields": Jsonb(result.rendered()),
            "evidence": Jsonb(result.evidence), "problems": Jsonb(result.problems),
            "errors": Jsonb(result.errors),
            "detail": Jsonb({**_detail(announcement_id, result.evidence),
                             "_dictionary": getattr(result, "dictionary_version", None)}),
            "model": result.model, "input_tokens": result.input_tokens,
            "output_tokens": result.output_tokens, "reasoning_tokens": result.reasoning_tokens,
            "cost_usd": result.cost_usd, "ttft_ms": result.ttft_ms, "total_ms": result.total_ms,
            "trace_id": result.trace_id,
        }


COLUMNS = ("status", "verified", "raw_verified", "fields", "evidence", "problems", "errors", "detail",
           "model", "input_tokens", "output_tokens", "reasoning_tokens", "cost_usd", "ttft_ms",
           "total_ms", "attempts", "error", "trace_id")
SAVE_ITEM = f"""
    UPDATE eval_run_items SET {", ".join(f"{name} = %({name})s" for name in COLUMNS)},
           updated_at = clock_timestamp()
    WHERE run_id = %(run_id)s AND announcement_id = %(announcement_id)s
"""


def execute(run_id, *, progress=None, should_stop=None, gate=None):
    """跑（或续跑）一次运行：只处理还没成功的那些份。返回 summary(run_id)。"""
    run = load_run(run_id)
    body = variants.prompt_body(run["prompt_version"], run["variant"]) if run["variant"] else None
    gate = gate or _Gate()
    with db.connect(autocommit=True) as conn:
        todo = [row["announcement_id"] for row in conn.execute(
            "SELECT announcement_id FROM eval_run_items WHERE run_id = %s AND status IN ('pending', 'failed') "
            "ORDER BY announcement_id", (run_id,))]
        conn.execute("UPDATE eval_runs SET status = 'running', stop_reason = NULL, finished_at = NULL "
                     "WHERE id = %s", (run_id,))
        done, streak, stop_reason = 0, 0, None
        queue = iter(todo)
        with ThreadPoolExecutor(max_workers=run["concurrency"], thread_name_prefix="eval") as pool:
            running = {}

            def submit():
                for announcement_id in queue:
                    running[pool.submit(process_one, run, announcement_id, gate, body)] = announcement_id
                    return True
                return False

            for _ in range(run["concurrency"]):
                submit()
            while running:
                finished, _ = wait(running, timeout=1.0, return_when=FIRST_COMPLETED)
                for future in finished:
                    announcement_id = running.pop(future)
                    try:
                        row = future.result()
                    except BudgetExhausted as exc:
                        stop_reason = stop_reason or f"网关预算用尽或密钥不可用：{exc}"[:300]
                        continue
                    conn.execute(SAVE_ITEM, {**dict.fromkeys(COLUMNS), **row, "run_id": run_id,
                                             "announcement_id": announcement_id})
                    done += 1
                    streak = streak + 1 if row["status"] == "failed" else 0
                    if streak >= BREAKER:
                        stop_reason = stop_reason or f"连着 {streak} 份失败，先停下查原因"
                    if progress:
                        progress(done, len(todo), row)
                if stop_reason is None and should_stop and should_stop():
                    stop_reason = "手动停止"
                if stop_reason is None:
                    for _ in finished:
                        submit()
        status = "stopped" if stop_reason else "finished"
        conn.execute("UPDATE eval_runs SET status = %s, stop_reason = %s, finished_at = clock_timestamp() "
                     "WHERE id = %s", (status, stop_reason, run_id))
    return summary(run_id)


def run(spec: RunSpec, **options):
    """建一次运行并跑完。给了 group_id 和 label 时，同组同标签的运行已存在就续跑它。"""
    run_id = find_run(spec.group_id, spec.label) if spec.group_id and spec.label else None
    if run_id is None:
        run_id = create_run(spec)
    return execute(run_id, **options)


SUMMARY = """
    SELECT count(*) AS total,
           count(*) FILTER (WHERE status = 'ok') AS ok,
           count(*) FILTER (WHERE status = 'failed') AS failed,
           count(*) FILTER (WHERE status = 'unavailable') AS unavailable,
           count(*) FILTER (WHERE status = 'pending') AS pending,
           count(*) FILTER (WHERE verified) AS verified,
           count(*) FILTER (WHERE raw_verified) AS raw_verified,
           sum(cost_usd) FILTER (WHERE status = 'ok') AS cost_total,
           count(cost_usd) FILTER (WHERE status = 'ok') AS cost_known,
           count(input_tokens) FILTER (WHERE status = 'ok') AS input_known,
           count(output_tokens) FILTER (WHERE status = 'ok') AS output_known,
           count(ttft_ms) FILTER (WHERE status = 'ok') AS ttft_known,
           count(total_ms) FILTER (WHERE status = 'ok') AS time_known,
           avg(cost_usd) FILTER (WHERE status = 'ok') AS cost_avg,
           avg(input_tokens) FILTER (WHERE status = 'ok') AS input_tokens_avg,
           avg(output_tokens) FILTER (WHERE status = 'ok') AS output_tokens_avg,
           avg(reasoning_tokens) FILTER (WHERE status = 'ok') AS reasoning_tokens_avg,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY ttft_ms) FILTER (WHERE status = 'ok') AS ttft_ms_p50,
           percentile_cont(0.95) WITHIN GROUP (ORDER BY ttft_ms) FILTER (WHERE status = 'ok') AS ttft_ms_p95,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY total_ms) FILTER (WHERE status = 'ok') AS total_ms_p50,
           percentile_cont(0.95) WITHIN GROUP (ORDER BY total_ms) FILTER (WHERE status = 'ok') AS total_ms_p95,
           avg(total_ms) FILTER (WHERE status = 'ok') AS total_ms_avg,
           max(model) AS model
    FROM eval_run_items WHERE run_id = %s
"""


def summary(run_id, conn=None):
    """一次运行的汇总：各状态份数、核对通过率、费用、token、首字延迟和总耗时的中位数与 95 分位。"""
    def read(c):
        run = c.execute("SELECT * FROM eval_runs WHERE id = %s", (run_id,)).fetchone()
        if run is None:
            raise ValueError(f"没有编号为 {run_id} 的运行")
        stats = c.execute(SUMMARY, (run_id,)).fetchone()
        return run, stats

    if conn is not None:
        run, stats = read(conn)
    else:
        with db.connect() as own:
            run, stats = read(own)
    attempted = stats["ok"] + stats["failed"]
    numbers = {key: (float(value) if value is not None and key not in ("model",) and not isinstance(value, int)
                     else value) for key, value in stats.items()}
    return {
        "run_id": run_id, "kind": run["kind"], "label": run["label"], "sample_set": run["sample_set"],
        "prompt_version": run["prompt_version"], "route": run["route"], "thinking": run["thinking"],
        "dict_version": run["dict_version"], "variant": run["variant"], "status": run["status"],
        "stop_reason": run["stop_reason"], "concurrency": run["concurrency"],
        "created_at": run["created_at"], "finished_at": run["finished_at"], **numbers,
        "verify_rate": stats["verified"] / stats["ok"] if stats["ok"] else None,
        "fail_rate": stats["failed"] / attempted if attempted else None,
    }


ESTIMATE = """
    SELECT count(*) AS samples, count(i.cost_usd) AS cost_known, avg(i.cost_usd) AS cost_avg,
           count(i.total_ms) AS time_known, avg(i.total_ms) AS ms_avg,
           count(i.input_tokens) AS input_known, avg(i.input_tokens) AS input_avg,
           count(i.output_tokens) AS output_known, avg(i.output_tokens) AS output_avg
    FROM eval_run_items i JOIN eval_runs r ON r.id = i.run_id
    WHERE i.status = 'ok' AND r.route = %(route)s AND r.thinking = %(thinking)s
      AND (%(version)s::text IS NULL OR r.prompt_version = %(version)s)
"""


def estimate(count, *, route, thinking=False, prompt_version=None, concurrency=4, conn=None):
    """按已经跑过的样本估这一批要花多少钱、多久。先找同一版提示词的样本，不够 5 份再放宽到同一路由。

    没有可参考的样本时返回 None：先用 pilot 跑几份再估。
    """
    def read(c):
        for version in (prompt_version, None):
            row = c.execute(ESTIMATE, {"route": route, "thinking": thinking, "version": version}).fetchone()
            if row["samples"] >= 5 and row["cost_known"] and row["time_known"]:
                return row, version
        return None, None

    if conn is not None:
        row, version = read(conn)
    else:
        with db.connect() as own:
            row, version = read(own)
    if row is None:
        return None
    cost = float(row["cost_avg"])
    seconds = float(row["ms_avg"]) / 1000
    return {
        "count": count, "samples": row["samples"],
        "basis": f"{route}{'（开思考）' if thinking else ''} 已跑过的 {row['samples']} 份"
                 + (f"（提示词 {version}）" if version else "（不分提示词版本）")
                 + f"，其中 {row['cost_known']} 份有费用、{row['time_known']} 份有耗时",
        "cost_known": row["cost_known"], "time_known": row["time_known"],
        "input_known": row["input_known"], "output_known": row["output_known"],
        "cost_per_doc_usd": cost, "cost_usd": count * cost,
        "seconds_per_doc": seconds, "seconds": count * seconds / max(1, concurrency),
        "input_tokens_avg": float(row["input_avg"]) if row["input_known"] else None,
        "output_tokens_avg": float(row["output_avg"]) if row["output_known"] else None,
    }
