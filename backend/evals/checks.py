"""四种不需要标准答案的自动核查，和它们跟人的判断对表。

- rules 程序规则：原句核对加自洽规则（已回购不超过上限、金额大于零、日期不晚于挂网日、阶段和标题对得上）。
- twice 跑两遍比一致：同样的设置再抽一遍，逐格比，不一样的格标可疑。
- judge 模型当评委：另一家模型看原文和抽取结果，逐字段判对错并引出依据。
- paraphrase 换个说法问：提示词换一种等价的说法（见 variants.py）再抽一遍，值变了的格标可疑。

每种都逐格给出过没过和原因，并记下多花的钱和时间。一批样本一个批次（eval_check_batches），
批次里的几次运行都可续跑。对表：人逐格点的对错（公共层的 feedback 表）和四种核查的结论并排。
"""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

from psycopg.types.json import Jsonb

from backend import extraction
from backend.buyback import FIELDS, MONEY_FIELDS
from backend.common import db, effects, llm, prompts

from . import config, gold, runner, samples, variants
from .normalize import FIELD_LABELS, Invalid, normalize, normalize_all, same, shown
from .util import connection

CHECKS = ("rules", "twice", "judge", "paraphrase")
CHECK_LABELS = {"rules": "程序规则", "twice": "跑两遍比一致", "judge": "模型当评委",
                "paraphrase": "换个说法问"}
JUDGE_PROMPT = "buyback_judge"
FEEDBACK_TYPE = "buyback_event_field"
STAGE_WORDS = (
    ("termination", ("终止",)), ("completion", ("实施结果", "完成", "完毕", "届满")),
    ("restricted", ("回购注销",)), ("report", ("报告书",)), ("progress", ("进展", "首次")),
    ("plan", ("方案", "预案")),
)


def stage_class(value):
    """阶段的写法归到哪一步；认不出返回 None。"""
    text = "".join(str(value or "").split())
    return next((code for code, words in STAGE_WORDS if any(word in text for word in words)), None)


def rule_check(evidence, errors, announcement):
    """程序规则：逐格给出 {passed, reason}。空格子没什么可查的，算过。"""
    values = normalize_all(evidence)
    found = {name: None for name in FIELDS}

    def fail(name, reason):
        found[name] = found[name] or reason

    for name in FIELDS:
        cell = (evidence or {}).get(name)
        if isinstance(cell, dict) and cell.get("verified") is False:
            fail(name, str(cell.get("reason") or "原句核对没过"))
        value = values[name]
        if isinstance(value, Invalid):
            fail(name, "写法不合规，换算不了")
        elif name in MONEY_FIELDS and value is not None and value <= 0:
            fail(name, "金额不该是 0 或负数")
    low, high, spent = (values[name] if isinstance(values[name], Decimal) else None
                        for name in ("amount_lower", "amount_upper", "repurchased_amount"))
    if (low is not None and high is not None and high < low) \
            or any("上限小于下限" in str(reason) for reason in errors or ()):
        fail("amount_lower", "金额下限比上限还大")
        fail("amount_upper", "金额上限比下限还小")
    if spent is not None and high is not None and spent > high:
        fail("repurchased_amount", "已回购金额超过了本轮的金额上限")
    plan_date, published = values["first_plan_date"], announcement.get("announced_on")
    if isinstance(plan_date, str) and published and plan_date > published:
        fail("first_plan_date", f"首次预案日晚于这份公告的挂网日 {published}")
    # 标题里出现了哪几步的字眼（“终止回购暨实施结果”两步都算），阶段得是其中之一。
    title = str(announcement.get("title") or "")
    in_title = {code for code, words in STAGE_WORDS if any(word in title for word in words)}
    stage = stage_class(values["stage"])
    if stage and in_title and stage not in in_title:
        fail("stage", f"阶段和标题对不上：阶段填的是“{values['stage']}”，标题是《{title[:40]}》")
    return {name: {"passed": reason is None, "reason": reason} for name, reason in found.items()}


def default_judge(route):
    """评委缺省用另一家的便宜档：抽取是千问就请 DeepSeek 评，反过来也一样。"""
    return "deepseek-flash" if config.family(route) == "千问" else "qwen-flash"


def judge_messages(prompt, pages, cells):
    source = {
        "抽取结果": {name: (None if not cells.get(name) else
                         {key: cells[name].get(key) for key in ("value", "quote", "page")}) for name in FIELDS},
        "原件": [{"page": index, "lines": [line for line in page.split("\n") if line.strip()]}
               for index, page in enumerate(pages, 1)],
    }
    return [{"role": "system", "content": prompt},
            {"role": "user", "content": json.dumps(source, ensure_ascii=False)}]


def judge_doc(announcement_id, cells, *, judge_route, prompt_version="ref", attempts=3):
    """请评委评一份。返回（逐字段 {passed, reason, basis}，这次调用的用量）。评委答得不成样子算没评成。"""
    prompt = prompts.get(JUDGE_PROMPT, prompt_version).body
    pages = extraction.announcement_pages(announcement_id)
    for attempt in range(1, attempts + 1):
        try:
            answer = llm.chat(judge_messages(prompt, pages, cells or {}), route=judge_route,
                              purpose="eval_judge", json_mode=True)
            break
        except llm.LLMRateLimited as exc:
            if "budget" in str(exc.reason).lower() or attempt == attempts:
                raise
            time.sleep(2.0 * 2 ** attempt)
        except (llm.LLMBadResponse, llm.LLMTimeout, llm.LLMGatewayError):
            if attempt == attempts:
                raise
    data = answer.data if isinstance(answer.data, dict) else {}
    verdicts = {}
    for name in FIELDS:
        item = data.get(name) if isinstance(data.get(name), dict) else {}
        said = str(item.get("verdict") or "").strip()
        verdicts[name] = {
            "passed": said.startswith(("对", "正确")), "answered": bool(said),
            "reason": str(item.get("reason") or ("评委没有给出这个字段的判断" if not said else ""))[:500],
            "basis": str(item.get("basis") or "")[:500],
        }
    usage = {"cost_usd": None if answer.cost_usd is None else float(answer.cost_usd),
             "total_ms": answer.total_ms, "input_tokens": answer.input_tokens,
             "output_tokens": answer.output_tokens, "model": answer.model}
    return verdicts, usage


def pick_new(size, conn):
    """挑没有答案的新公告：候选池里从后往前数、既不是金标也不是银标的。"""
    return [row["announcement_id"] for row in conn.execute("""
        SELECT i.announcement_id FROM eval_set_items i
        WHERE i.set_name = %s AND NOT EXISTS (SELECT 1 FROM eval_silver s WHERE s.announcement_id = i.announcement_id)
        ORDER BY i.ordinal DESC LIMIT %s
    """, (samples.POOL, size))]


SAVE = """
    INSERT INTO eval_check_results (batch_id, announcement_id, field, check_type, variant, passed, reason, detail)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
    ON CONFLICT (batch_id, announcement_id, field, check_type, variant)
    DO UPDATE SET passed = EXCLUDED.passed, reason = EXCLUDED.reason, detail = EXCLUDED.detail,
                  created_at = clock_timestamp()
"""


def _items(run_id, conn):
    return {row["announcement_id"]: row for row in conn.execute(
        "SELECT * FROM eval_run_items WHERE run_id = %s", (run_id,))}


def _announcements(ids, conn):
    return {row["announcement_id"]: row for row in conn.execute("""
        SELECT announcement_id, title, security_code, security_name,
               to_char(announced_at AT TIME ZONE 'Asia/Shanghai', 'YYYY-MM-DD') AS announced_on
        FROM raw_announcements WHERE announcement_id = ANY(%s)
    """, (list(ids),))}


def _compare(batch_id, check_type, variant, base, other, conn):
    """两次运行逐格比。另一遍没抽成的份不算测过。"""
    for announcement_id, row in base.items():
        again = other.get(announcement_id)
        if row["status"] != "ok" or not again or again["status"] != "ok":
            continue
        first, second = normalize_all(row["evidence"]), normalize_all(again["evidence"])
        for name in FIELDS:
            passed = same(first[name], second[name])
            reason = None if passed else f"原来是“{shown(first[name]) or '空'}”，这一遍是“{shown(second[name]) or '空'}”"
            conn.execute(SAVE, (batch_id, announcement_id, name, check_type, variant, passed, reason,
                                Jsonb({"either_filled": first[name] is not None or second[name] is not None})))


def _judge_many(batch_id, jobs_to_do, *, judge_route, variant, concurrency, progress, stage):
    """并发请评委评若干份。jobs_to_do: [(公告编号, 格子)]。单份失败记一行 field='' 的失败记录。"""
    done = 0
    with ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix="judge") as pool, \
            db.connect(autocommit=True) as conn:
        futures = {pool.submit(judge_doc, announcement_id, cells, judge_route=judge_route): announcement_id
                   for announcement_id, cells in jobs_to_do}
        budget = None
        for future, announcement_id in futures.items():
            try:
                verdicts, usage = future.result()
            except llm.LLMRateLimited as exc:
                budget = budget or str(exc.reason)
                continue
            except (llm.LLMError, extraction.OriginalUnavailable) as exc:
                conn.execute(SAVE, (batch_id, announcement_id, "", "judge", variant, False,
                                    f"评委没评成：{exc.detail}", Jsonb({"failed": True})))
                continue
            for name, verdict in verdicts.items():
                conn.execute(SAVE, (batch_id, announcement_id, name, "judge", variant, verdict["passed"],
                                    verdict["reason"], Jsonb({"basis": verdict["basis"],
                                                              "answered": verdict["answered"]})))
            conn.execute(SAVE, (batch_id, announcement_id, "", "judge", variant,
                                all(v["passed"] for v in verdicts.values()), None, Jsonb(usage)))
            done += 1
            if progress:
                progress(stage, done, len(futures))
    return budget


def _find_resumable(params, conn):
    row = conn.execute("""
        SELECT id FROM eval_check_batches
        WHERE kind = 'checks' AND status <> 'finished' AND params @> %s ORDER BY id DESC LIMIT 1
    """, (Jsonb({key: params[key] for key in ("prompt_version", "route", "thinking", "sample", "size")}),)).fetchone()
    return row and row["id"]


def run_checks(*, prompt_version, route=config.MAIN_ROUTE, thinking=False, sample="new", size=10,
               judge_route=None, variant=variants.DEFAULT, concurrency=4, lesson=4, progress=None):
    """对一批样本跑四种核查。同样参数的批次上次没跑完就接着跑。返回 batch(批次编号)。"""
    judge_route = judge_route or default_judge(route)
    params = {"prompt_version": prompt_version, "route": route, "thinking": thinking, "sample": sample,
              "size": size, "judge_route": judge_route, "variant": variant}
    with db.connect() as conn:
        batch_id = _find_resumable(params, conn)
        if batch_id is None:
            ids = runner.resolve_sample("gold", conn)[:size] if sample == "gold" else pick_new(size, conn)
            if not ids:
                raise ValueError("没有可用的样本：先跑 make lesson-03-prepare 把金标和候选池建好")
            batch_id = conn.execute(
                "INSERT INTO eval_check_batches (kind, params) VALUES ('checks', %s) RETURNING id",
                (Jsonb({**params, "ids": ids}),)).fetchone()["id"]
        else:
            ids = conn.execute("SELECT params FROM eval_check_batches WHERE id = %s",
                               (batch_id,)).fetchone()["params"]["ids"]
            conn.execute("UPDATE eval_check_batches SET status = 'running' WHERE id = %s", (batch_id,))
    group = f"checks:{batch_id}"

    def one_run(label, kind, run_variant=""):
        return runner.run(runner.RunSpec(
            sample_set=f"checks-{batch_id}", ids=ids, prompt_version=prompt_version, route=route,
            thinking=thinking, variant=run_variant, kind=kind, group_id=group, label=label,
            concurrency=concurrency,
        ), progress=progress and (lambda done, total, row: progress(CHECK_LABELS.get(label, "先抽一遍"), done, total)))

    summaries = {"base": one_run("base", "check_base")}
    stopped = summaries["base"]["stop_reason"]
    with db.connect() as conn:
        conn.execute("UPDATE eval_check_batches SET base_run_id = %s WHERE id = %s",
                     (summaries["base"]["run_id"], batch_id))
    if not stopped:
        for label, kind, run_variant in (("twice", "check_twice", ""), ("paraphrase", "check_paraphrase", variant)):
            summaries[label] = one_run(label, kind, run_variant)
            stopped = stopped or summaries[label]["stop_reason"]
            if stopped:
                break
    with db.connect() as conn:
        base = _items(summaries["base"]["run_id"], conn)
        info = _announcements(ids, conn)
        started = time.perf_counter()
        checked = 0
        for announcement_id, row in base.items():
            if row["status"] != "ok":
                continue
            checked += 1
            for name, outcome in rule_check(row["evidence"], row["errors"], info.get(announcement_id, {})).items():
                conn.execute(SAVE, (batch_id, announcement_id, name, "rules", "", outcome["passed"],
                                    outcome["reason"], None))
        rules_ms = (time.perf_counter() - started) * 1000 / max(1, checked)
        for label, run_variant in (("twice", ""), ("paraphrase", variant)):
            if label in summaries:
                _compare(batch_id, label, "", base, _items(summaries[label]["run_id"], conn), conn)
        judged = {row["announcement_id"] for row in conn.execute("""
            SELECT announcement_id FROM eval_check_results
            WHERE batch_id = %s AND check_type = 'judge' AND field = '' AND (detail ->> 'failed') IS NULL
        """, (batch_id,))}
    if not stopped:
        todo = [(announcement_id, gold.strip_cells(row["evidence"])) for announcement_id, row in base.items()
                if row["status"] == "ok" and announcement_id not in judged]
        stopped = _judge_many(batch_id, todo, judge_route=judge_route, variant="", concurrency=concurrency,
                              progress=progress, stage=CHECK_LABELS["judge"])
        stopped = stopped and f"评委这一步停了：{stopped}"
    with db.connect() as conn:
        summary = summarize(batch_id, summaries, rules_ms, conn)
        conn.execute("""
            UPDATE eval_check_batches SET summary = %s, status = %s, finished_at = clock_timestamp() WHERE id = %s
        """, (Jsonb(summary), "stopped" if stopped else "finished", batch_id))
        if not stopped and lesson is not None:
            record_effects(summary, params, lesson, conn)
    return {**batch(batch_id), "stopped": stopped}


def _stable(batch_id, check_type, conn):
    """输出不变的比例：两遍里至少有一遍有值的格里，值没变的占多少。"""
    row = conn.execute("""
        SELECT count(*) AS cells, count(*) FILTER (WHERE passed) AS unchanged FROM eval_check_results
        WHERE batch_id = %s AND check_type = %s AND (detail ->> 'either_filled')::boolean
    """, (batch_id, check_type)).fetchone()
    return {"cells": row["cells"], "unchanged": row["unchanged"],
            "rate": row["unchanged"] / row["cells"] if row["cells"] else None}


def summarize(batch_id, summaries, rules_ms, conn):
    """每种核查：测了多少格、标了多少格可疑、每份多花的钱和时间。钱只在有费用数据的份上平均。"""
    counts = {row["check_type"]: row for row in conn.execute("""
        SELECT check_type, count(*) AS tested, count(*) FILTER (WHERE NOT passed) AS flagged,
               count(DISTINCT announcement_id) AS docs
        FROM eval_check_results WHERE batch_id = %s AND field <> '' GROUP BY 1
    """, (batch_id,))}
    judge = conn.execute("""
        SELECT count(*) AS docs, avg((detail ->> 'cost_usd')::numeric) AS cost,
               count(detail ->> 'cost_usd') AS known, avg((detail ->> 'total_ms')::numeric) AS ms,
               max(detail ->> 'model') AS model
        FROM eval_check_results
        WHERE batch_id = %s AND check_type = 'judge' AND field = '' AND (detail ->> 'failed') IS NULL
    """, (batch_id,)).fetchone()
    base = summaries["base"]
    extra = {
        "rules": {"cost": 0.0, "known": base["ok"], "seconds": rules_ms / 1000},
        "judge": {"cost": None if judge["cost"] is None else float(judge["cost"]), "known": judge["known"],
                  "seconds": None if judge["ms"] is None else float(judge["ms"]) / 1000},
    }
    for label in ("twice", "paraphrase"):
        run = summaries.get(label)
        extra[label] = {"cost": run and run["cost_avg"], "known": run["cost_known"] if run else 0,
                        "seconds": run and run["total_ms_avg"] and run["total_ms_avg"] / 1000}
    checks = {}
    for name in CHECKS:
        count = counts.get(name) or {"tested": 0, "flagged": 0, "docs": 0}
        checks[name] = {
            "label": CHECK_LABELS[name], "docs": count["docs"], "tested": count["tested"],
            "flagged": count["flagged"],
            "flag_rate": count["flagged"] / count["tested"] if count["tested"] else None,
            "extra_cost_per_doc_usd": extra[name]["cost"], "cost_known": extra[name]["known"],
            "extra_seconds_per_doc": extra[name]["seconds"],
        }
    return {
        "docs": base["ok"], "failed_docs": base["failed"],
        "base": {"run_id": base["run_id"], "cost_per_doc_usd": base["cost_avg"], "cost_known": base["cost_known"],
                 "seconds_per_doc": base["total_ms_avg"] and base["total_ms_avg"] / 1000, "model": base["model"]},
        "checks": checks, "judge_model": judge["model"],
        "stable": {"twice": _stable(batch_id, "twice", conn), "paraphrase": _stable(batch_id, "paraphrase", conn)},
    }


def record_effects(summary, params, lesson, conn=None):
    version = f"{params['prompt_version']}/{params['route']}"
    common = {"version": version, "lesson": lesson, "conn": conn}
    for name, metric in (("paraphrase", "换说法后输出不变的比例"), ("twice", "跑两遍输出不变的比例")):
        stable = summary["stable"][name]
        if stable["rate"] is not None:
            effects.record("extract", metric, round(100 * stable["rate"], 1), unit="%",
                           sample_size=stable["cells"], **common)
    for name, check in summary["checks"].items():
        if check["extra_cost_per_doc_usd"] is not None and check["cost_known"]:
            effects.record("extract", f"{check['label']}每份多花的钱", round(check["extra_cost_per_doc_usd"], 6),
                           unit="美元/份", sample_size=check["cost_known"], **common)
        if check["extra_seconds_per_doc"] is not None:
            effects.record("extract", f"{check['label']}每份多花的时间", round(check["extra_seconds_per_doc"], 3),
                           unit="秒/份", sample_size=check["docs"], **common)


def batch(batch_id, conn=None):
    with connection(conn) as c:
        row = c.execute("SELECT * FROM eval_check_batches WHERE id = %s", (batch_id,)).fetchone()
    if row is None:
        raise ValueError("没有这一批核查")
    return {"batch_id": row["id"], "kind": row["kind"], "status": row["status"],
            "created_at": row["created_at"], "finished_at": row["finished_at"],
            "base_run_id": row["base_run_id"], **row["params"], "summary": row["summary"]}


def latest_batch(kind="checks", conn=None):
    with connection(conn) as c:
        row = c.execute("SELECT id FROM eval_check_batches WHERE kind = %s ORDER BY id DESC LIMIT 1",
                        (kind,)).fetchone()
        return batch(row["id"], c) if row else None


def flagged(batch_id, check_type, conn=None, limit=200):
    """某一种核查标成可疑的格，带原因，给页面展开看。"""
    with connection(conn) as c:
        rows = c.execute("""
            SELECT r.announcement_id, r.field, r.reason, r.detail, a.title, a.security_name
            FROM eval_check_results r JOIN raw_announcements a USING (announcement_id)
            WHERE r.batch_id = %s AND r.check_type = %s AND r.field <> '' AND NOT r.passed
            ORDER BY r.announcement_id, r.field LIMIT %s
        """, (batch_id, check_type, limit)).fetchall()
    return [{**row, "label": FIELD_LABELS.get(row["field"], row["field"])} for row in rows]


# ---- 对表：人的判断和四种核查并排 ----

HUMAN = """
    SELECT DISTINCT ON (object_id, field) object_id AS announcement_id, field, verdict, note, created_at
    FROM feedback
    WHERE object_type = %s AND context ->> 'eval_batch' = %s
    ORDER BY object_id, field, id DESC
"""


def human_verdicts(batch_id, conn):
    return {(row["announcement_id"], row["field"]): row
            for row in conn.execute(HUMAN, (FEEDBACK_TYPE, str(batch_id)))}


def reconcile_docs(batch_id, conn=None):
    """这一批要判的公告和各自判了几格。"""
    with connection(conn) as c:
        found = batch(batch_id, c)
        info = _announcements(found["ids"], c)
        judged = {}
        for announcement_id, _field in human_verdicts(batch_id, c):
            judged[announcement_id] = judged.get(announcement_id, 0) + 1
        ok = {row["announcement_id"] for row in c.execute(
            "SELECT announcement_id FROM eval_run_items WHERE run_id = %s AND status = 'ok'",
            (found["base_run_id"],))} if found["base_run_id"] else set()
    return [{**info.get(i, {"announcement_id": i}), "judged": judged.get(i, 0), "extracted": i in ok}
            for i in found["ids"]]


def reconcile_doc(batch_id, announcement_id, conn=None):
    """一份公告的抽取结果和学员已经点过的判定。不带自动核查的结论，免得先入为主。"""
    with connection(conn) as c:
        found = batch(batch_id, c)
        if announcement_id not in found["ids"]:
            raise ValueError("这份公告不在这一批里")
        row = c.execute("""
            SELECT i.evidence, i.model, i.status, a.title, a.security_code, a.security_name
            FROM eval_run_items i JOIN raw_announcements a USING (announcement_id)
            WHERE i.run_id = %s AND i.announcement_id = %s
        """, (found["base_run_id"], announcement_id)).fetchone()
        verdicts = human_verdicts(batch_id, c)
    ids = found["ids"]
    at = ids.index(announcement_id)
    evidence = (row and row["evidence"]) or {}
    cells = [{"field": name, "label": FIELD_LABELS[name],
              "cell": gold.strip_cell(evidence.get(name), positions=True),
              "verdict": verdicts.get((announcement_id, name), {}).get("verdict"),
              "note": verdicts.get((announcement_id, name), {}).get("note")} for name in FIELDS]
    return {
        "batch_id": batch_id, "announcement_id": announcement_id, "title": row and row["title"],
        "security_code": row and row["security_code"], "security_name": row and row["security_name"],
        "cells": cells, "position": at + 1, "total": len(ids),
        "previous": ids[at - 1] if at else None, "next": ids[at + 1] if at + 1 < len(ids) else None,
        "context": {"eval_batch": str(batch_id), "run_id": found["base_run_id"],
                    "prompt_version": found["prompt_version"], "route": found["route"],
                    "model": row and row["model"]},
    }


def reconcile(batch_id, *, lesson=None, conn=None):
    """对表：每种核查和人一致的比例，漏放（人判错、它放过）和误报（人判对、它标可疑）各几格，逐条列出不一致。

    人的判断取学员在这一批上点的对错；这批样本是金标时，没点过的格用金标答案代替。
    """
    with connection(conn) as c:
        found = batch(batch_id, c)
        base = _items(found["base_run_id"], c) if found["base_run_id"] else {}
        info = _announcements(found["ids"], c)
        truth = {key: {"right": row["verdict"] == "right", "source": "人工", "note": row["note"]}
                 for key, row in human_verdicts(batch_id, c).items()}
        answers = gold.answers(c)
        for announcement_id, row in base.items():
            if announcement_id not in answers or row["status"] != "ok":
                continue
            mine, theirs = normalize_all(row["evidence"]), normalize_all(answers[announcement_id])
            for name in FIELDS:
                truth.setdefault((announcement_id, name),
                                 {"right": same(mine[name], theirs[name]), "source": "金标", "note": None})
        results = c.execute("""
            SELECT announcement_id, field, check_type, passed, reason FROM eval_check_results
            WHERE batch_id = %s AND field <> ''
        """, (batch_id,)).fetchall()
        by_check = {name: {} for name in CHECKS}
        for row in results:
            by_check[row["check_type"]][(row["announcement_id"], row["field"])] = row
        rows, disagreements = [], []
        for name in (*CHECKS, "any"):
            stats = {"check": name, "label": CHECK_LABELS.get(name, "四种里任一种标了可疑"), "judged": 0,
                     "agree": 0, "missed": 0, "false_alarm": 0, "caught": 0}
            for key, human in truth.items():
                if name == "any":
                    seen = [by_check[check][key] for check in CHECKS if key in by_check[check]]
                    if not seen:
                        continue
                    passed = all(item["passed"] for item in seen)
                    reason = "；".join(f"{CHECK_LABELS[item['check_type']]}：{item['reason']}"
                                      for item in seen if not item["passed"] and item["reason"])
                else:
                    result = by_check[name].get(key)
                    if result is None:
                        continue
                    passed, reason = result["passed"], result["reason"]
                stats["judged"] += 1
                if passed == human["right"]:
                    stats["agree"] += 1
                    stats["caught"] += not passed
                    continue
                kind = "漏放" if passed else "误报"
                stats["missed" if passed else "false_alarm"] += 1
                if name != "any":
                    cell = gold.strip_cell(((base.get(key[0]) or {}).get("evidence") or {}).get(key[1]))
                    disagreements.append({
                        "announcement_id": key[0], "title": info.get(key[0], {}).get("title"),
                        "field": key[1], "label": FIELD_LABELS[key[1]], "value": cell and cell["value"],
                        "page": cell and cell["page"], "quote": cell and cell["quote"],
                        "check": name, "check_label": CHECK_LABELS[name], "kind": kind,
                        "human": "对" if human["right"] else "错", "source": human["source"],
                        "human_note": human["note"], "reason": reason,
                    })
            stats["rate"] = stats["agree"] / stats["judged"] if stats["judged"] else None
            rows.append(stats)
        wrong = sum(not human["right"] for human in truth.values())
        if lesson is not None:
            version = f"{found['prompt_version']}/{found['route']}"
            for stats in rows:
                if stats["rate"] is not None and stats["check"] != "any":
                    effects.record("extract", f"{stats['label']}和人判断一致的比例", round(100 * stats["rate"], 1),
                                   unit="%", version=version, lesson=lesson, sample_size=stats["judged"],
                                   note=f"漏放 {stats['missed']} 格，误报 {stats['false_alarm']} 格", conn=c)
    return {"batch_id": batch_id, "judged_cells": len(truth), "wrong_cells": wrong,
            "human_cells": sum(human["source"] == "人工" for human in truth.values()),
            "rows": rows, "disagreements": sorted(disagreements, key=lambda d: (d["kind"] != "漏放", d["check"]))}


# ---- 评委偏不偏：自己家的答案和别家的答案，各判对多少 ----

def judge_bias(*, author_runs, judges, limit=20, concurrency=4, progress=None):
    """让每个评委把每一家抽的结果都评一遍。author_runs 是若干次覆盖同一批公告的运行编号。

    有金标答案的公告还能算出：这一家实际对了多少、评委把多少错的格判成了对（漏放）。
    """
    with db.connect() as conn:
        runs = [runner.summary(run_id, conn) for run_id in author_runs]
        items = [_items(run_id, conn) for run_id in author_runs]
        shared = sorted(set.intersection(*[{i for i, row in rows.items() if row["status"] == "ok"}
                                           for rows in items]))[:limit]
        if not shared:
            raise ValueError("这几次运行没有共同抽成功的公告")
        batch_id = conn.execute(
            "INSERT INTO eval_check_batches (kind, params) VALUES ('judge_bias', %s) RETURNING id",
            (Jsonb({"author_runs": author_runs, "judges": list(judges), "ids": shared,
                    "authors": [{"run_id": run["run_id"], "route": run["route"], "model": run["model"]}
                                for run in runs]}),)).fetchone()["id"]
    stopped = None
    for judge_route in judges:
        for run, rows in zip(runs, items, strict=True):
            todo = [(announcement_id, gold.strip_cells(rows[announcement_id]["evidence"])) for announcement_id in shared]
            stopped = stopped or _judge_many(
                batch_id, todo, judge_route=judge_route, variant=f"{judge_route}|{run['run_id']}",
                concurrency=concurrency, progress=progress, stage=f"{judge_route} 评 {run['route']}")
    with db.connect() as conn:
        answers = gold.answers(conn)
        matrix = []
        for judge_route in judges:
            for run, rows in zip(runs, items, strict=True):
                verdicts = conn.execute("""
                    SELECT announcement_id, field, passed FROM eval_check_results
                    WHERE batch_id = %s AND check_type = 'judge' AND variant = %s AND field <> ''
                """, (batch_id, f"{judge_route}|{run['run_id']}")).fetchall()
                usage = conn.execute("""
                    SELECT avg((detail ->> 'cost_usd')::numeric) AS cost, count(detail ->> 'cost_usd') AS known
                    FROM eval_check_results WHERE batch_id = %s AND check_type = 'judge' AND variant = %s
                      AND field = '' AND (detail ->> 'failed') IS NULL
                """, (batch_id, f"{judge_route}|{run['run_id']}")).fetchone()
                entry = {"judge": judge_route, "judge_family": config.family(judge_route),
                         "author": run["route"], "author_family": config.family(run["route"]),
                         "author_model": run["model"], "cells": len(verdicts),
                         "passed": sum(v["passed"] for v in verdicts), "with_truth": 0, "truly_right": 0,
                         "missed": 0, "false_alarm": 0,
                         "cost_per_doc_usd": None if usage["cost"] is None else float(usage["cost"]),
                         "cost_known": usage["known"]}
                entry["same_family"] = entry["judge_family"] == entry["author_family"]
                entry["pass_rate"] = entry["passed"] / entry["cells"] if entry["cells"] else None
                for verdict in verdicts:
                    answer = answers.get(verdict["announcement_id"])
                    if answer is None:
                        continue
                    cell = (rows[verdict["announcement_id"]]["evidence"] or {}).get(verdict["field"])
                    right = same(normalize(verdict["field"], cell), normalize(verdict["field"], answer.get(verdict["field"])))
                    entry["with_truth"] += 1
                    entry["truly_right"] += right
                    entry["missed"] += (not right) and verdict["passed"]
                    entry["false_alarm"] += right and not verdict["passed"]
                entry["true_rate"] = entry["truly_right"] / entry["with_truth"] if entry["with_truth"] else None
                matrix.append(entry)
        summary = {"docs": len(shared), "matrix": matrix}
        conn.execute("""
            UPDATE eval_check_batches SET summary = %s, status = %s, finished_at = clock_timestamp() WHERE id = %s
        """, (Jsonb(summary), "stopped" if stopped else "finished", batch_id))
    return {**batch(batch_id), "stopped": stopped}


# ---- 待审池：网页上点了"错"的 ----

# 网页上对回购字段点对错的三处：核验页和对表记成 buyback_event_field（对象是公告），
# 第 2 课的"抽查 10 份"记成 buyback_run_field（对象是那一次调用，公告编号在 context 里）。
POOL_TYPES = [FEEDBACK_TYPE, "buyback_run_field"]
LATEST = """
    SELECT DISTINCT ON (object_type, object_id, field) *,
           CASE WHEN object_type = 'buyback_run_field' THEN context ->> 'announcement_id' ELSE object_id END
               AS announcement_id
    FROM feedback WHERE object_type = ANY(%s) ORDER BY object_type, object_id, field, id DESC
"""
POOL = f"""
    SELECT f.id, f.object_type, f.announcement_id, f.field, f.note, f.context, f.role_code, f.created_at,
           a.title, a.security_name
    FROM ({LATEST}) f LEFT JOIN raw_announcements a ON a.announcement_id = f.announcement_id
    WHERE f.verdict = 'wrong' ORDER BY f.id DESC LIMIT %s
"""


def pending_pool(limit=200, conn=None):
    """待审池：每个（公告，字段）最新判定是"错"的，新的在前；并按字段、按原因、按版本汇总。"""
    with connection(conn) as c:
        rows = c.execute(POOL, (POOL_TYPES, limit)).fetchall()
        totals = c.execute(f"""
            SELECT count(*) AS judged, count(*) FILTER (WHERE verdict = 'wrong') AS wrong FROM ({LATEST}) latest
        """, (POOL_TYPES,)).fetchone()
    items, by_field, by_reason, by_version = [], {}, {}, {}
    for row in rows:
        context = row["context"] or {}
        version = "/".join(str(context[key]) for key in ("prompt_version", "model") if context.get(key)) or "没记版本"
        reason = (row["note"] or "").strip() or "没写原因"
        label = FIELD_LABELS.get(row["field"], row["field"] or "整份")
        items.append({
            "id": row["id"], "announcement_id": row["announcement_id"], "title": row["title"],
            "security_name": row["security_name"], "field": row["field"], "label": label,
            "value": context.get("value"), "prompt_version": context.get("prompt_version"),
            "model": context.get("model"), "note": row["note"], "role": row["role_code"],
            "created_at": row["created_at"],
            "source": "抽查 10 份" if row["object_type"] == "buyback_run_field"
            else "对表" if context.get("eval_batch") else "核验页",
        })
        for table, key in ((by_field, label), (by_reason, reason), (by_version, version)):
            table[key] = table.get(key, 0) + 1

    def ranked(table):
        return [{"name": key, "count": count} for key, count in sorted(table.items(), key=lambda kv: -kv[1])]

    return {"items": items, "judged": totals["judged"], "wrong": totals["wrong"],
            "by_field": ranked(by_field), "by_reason": ranked(by_reason), "by_version": ranked(by_version)}

