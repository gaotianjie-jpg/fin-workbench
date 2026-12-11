"""人确认之后才取数。历史记录按岗位、回放参数和冻结的业务时点读取。"""

from decimal import Decimal
from time import monotonic
from uuid import uuid4

import psycopg
from fastapi import HTTPException
from psycopg.types.json import Jsonb

from backend.common import db, feedback

from . import generation
from .plan import Plan, compile_plan, detail_rows, query_rows
from .quiz import Q

TURN = """
    SELECT t.*, d.decision AS decided, d.comment, d.result, d.grade, d.exec_ms
    FROM query_turns t LEFT JOIN query_decisions d ON d.turn_id=t.id
"""
INSERT = """
    INSERT INTO query_turns
        (thread_id,attempt,question,feedback,quiz_run,quiz_no,source,card,sql,explanation,chart,
         route,model,cost_usd,total_ms,as_of,effective_at,role_code,trace_id)
    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id
"""


def public_turn(row):
    decision = None
    if row["decided"]:
        saved = row["result"] or {}
        decision = {
            "decision": row["decided"],
            "comment": row["comment"],
            "rows": saved.get("rows", []) if isinstance(saved, dict) else saved,
            "details": saved.get("details", []) if isinstance(saved, dict) else [],
            "grade": row["grade"],
            "exec_ms": row["exec_ms"],
        }
    # 课堂上不提前揭晓哪一题是埋的口径错误。
    visible = (
        "id",
        "question",
        "quiz_no",
        "quiz_run",
        "attempt",
        "card",
        "sql",
        "explanation",
        "cost_usd",
        "total_ms",
        "model",
        "feedback",
        "effective_at",
    )
    return {
        **{k: row[k] for k in visible},
        "source": "课前草稿" if row["quiz_no"] and row["attempt"] == 1 else "现场生成",
        "preparation": row["chart"].get("preparation"),
        "failed_retries": row["chart"].get("failed_retries", 0),
        "decision": decision,
    }


def lock(conn, label):
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 7))", (label,))


def in_context(row, ctx):
    if not row or row["role_code"] != ctx.role or row["as_of"] != ctx.as_of:
        raise HTTPException(404, "当前岗位和回放时点下没有这份记录")
    return row


def turn(conn, index, ctx):
    row = conn.execute(TURN + " WHERE t.id=%s", (index,)).fetchone()
    return in_context(row, ctx)


def run_rows(conn, run, ctx):
    rows = conn.execute(
        TURN + " WHERE t.quiz_run=%s ORDER BY t.quiz_no,t.attempt", (run,)
    ).fetchall()
    for row in rows:
        in_context(row, ctx)
    return rows


def insert(conn, ctx, draft, *, question, cutoff, thread, no=None, run=None, attempt=1, note=None):
    plan = Plan.model_validate(draft["plan"])
    spec = compile_plan(plan, cutoff)
    row = conn.execute(
        INSERT,
        (
            thread,
            attempt,
            question,
            note,
            run,
            no,
            draft["source"],
            Jsonb(spec["card"]),
            spec["sql"],
            Jsonb(spec["explanation"]),
            Jsonb(
                {
                    "plan": plan.model_dump(),
                    "preparation": draft.get("preparation"),
                    "failed_retries": draft.get("failed_retries", 0),
                }
            ),
            draft["route"],
            draft["model"],
            draft["cost_usd"],
            draft["total_ms"],
            ctx.as_of,
            cutoff,
            ctx.role,
            ctx.trace_id,
        ),
    ).fetchone()
    return public_turn(turn(conn, row["id"], ctx))


def start(conn, ctx, question=None, no=None, run=None):
    started = monotonic()
    prior = []
    if no:
        lock(conn, run)
        prior = run_rows(conn, run, ctx)
        existing = [r for r in prior if r["quiz_no"] == no]
        if existing:
            return public_turn(existing[-1])
        template = Q[no - 1]
        kind = "trap" if template.trap else "model"
        draft = generation.cached(conn, no, kind)
        if not draft:
            raise HTTPException(409, "请主控先运行第 7 课 prepare 和 setup")
        # 课前费用归课前；复用已生成的题目，课堂这次没有发起模型调用。
        preparation = {k: draft[k] for k in ("cost_usd", "total_ms", "model")}
        draft = {
            **draft,
            "preparation": preparation,
            "cost_usd": 0,
            "total_ms": max(1, round((monotonic() - started) * 1000)),
        }
        question = template.text
    else:
        draft = generation.model_draft(question, ctx.trace_id)
    cutoff = (
        prior[0]["effective_at"]
        if prior
        else conn.execute("SELECT app_as_of() AS t").fetchone()["t"]
    )
    return insert(
        conn, ctx, draft, question=question, cutoff=cutoff, thread=uuid4().hex, no=no, run=run
    )


def json_rows(rows):
    # 金额在数据库里是十进制，导出不要经过浮点数。
    return [
        {key: str(v) if isinstance(v, Decimal) else v for key, v in row.items()} for row in rows
    ]


def read_numbers(ctx, cutoff, plan, gold, *, sample=False):
    with db.session(ctx, as_of=cutoff, identity="analyst") as reader:
        reader.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        if reader.execute("SELECT current_user AS u").fetchone()["u"] != "ro_analyst":
            raise HTTPException(503, "问数连接未使用只读账号 ro_analyst，请主控核对连接配置")
        rows = json_rows(query_rows(reader, plan, cutoff))
        expected = json_rows(query_rows(reader, gold, cutoff)) if gold else None
        details = json_rows(detail_rows(reader, plan, cutoff)) if sample else []
    return rows, expected, details


def confirm(conn, ctx, index):
    lock(conn, f"turn/{index}")
    row = turn(conn, index, ctx)
    if row["decided"] == "confirm":
        return public_turn(row)
    if row["decided"]:
        raise HTTPException(409, "这张卡已打回，请确认新卡")
    plan = Plan.model_validate(row["chart"]["plan"])
    if compile_plan(plan, row["effective_at"])["sql"] != row["sql"]:
        raise HTTPException(409, "查询模板已更新，请重新出卡再确认")
    gold = Q[row["quiz_no"] - 1].gold if row["quiz_no"] else None
    start = monotonic()
    rows, expected, details = read_numbers(ctx, row["effective_at"], plan, gold, sample=True)
    exec_ms = max(1, round((monotonic() - start) * 1000))
    grade = (
        {
            "answer_ok": rows == expected,
            "card_ok": plan == gold,
            "expected_rows": expected,
            "expected_card": compile_plan(gold, row["effective_at"])["card"],
        }
        if gold
        else None
    )
    conn.execute(
        """
        INSERT INTO query_decisions (turn_id,decision,result,row_count,exec_ms,grade,role_code)
        VALUES (%s,'confirm',%s,%s,%s,%s,%s)
    """,
        (
            index,
            Jsonb({"rows": rows, "details": details}),
            len(rows),
            exec_ms,
            Jsonb(grade) if grade else None,
            ctx.role,
        ),
    )
    feedback.record(
        "query_card", str(index), "right", role=ctx.role, trace_id=ctx.trace_id, conn=conn
    )
    return public_turn(turn(conn, index, ctx))


def reject(conn, ctx, index, field, comment):
    lock(conn, f"turn/{index}")
    row = turn(conn, index, ctx)
    if row["decided"] == "confirm":
        raise HTTPException(409, "本次已确认，重新提问可比较另一套口径")
    if row["decided"] == "reject":
        later = conn.execute(
            TURN + " WHERE t.thread_id=%s AND t.attempt=%s", (row["thread_id"], row["attempt"] + 1)
        ).fetchone()
        if later:
            return public_turn(later)
    else:
        trap = Q[row["quiz_no"] - 1] if row["quiz_no"] else None
        found = row["source"] == "planted" and trap and field == trap.field
        grade = {"field": field, "found": bool(found)}
        conn.execute(
            """
            INSERT INTO query_decisions (turn_id,decision,comment,grade,role_code)
            VALUES (%s,'reject',%s,%s,%s)
        """,
            (index, comment, Jsonb(grade), ctx.role),
        )
        feedback.record(
            "query_card",
            str(index),
            "wrong",
            field=field,
            note=comment,
            role=ctx.role,
            trace_id=ctx.trace_id,
            conn=conn,
        )


def record_failed_revision(conn, ctx, index, elapsed):
    # 网关已经尝试过的请求可能收费。失败打回也要留收据，否则下一次成功时会低估费用。
    entry = conn.execute(
        """
        SELECT id, CASE WHEN cost_usd >= 0 AND cost_usd < 'Infinity' THEN cost_usd END AS cost_usd
        FROM llm_calls WHERE trace_id=%s AND purpose='nl2sql'
        ORDER BY id DESC LIMIT 1
    """,
        (ctx.trace_id,),
    ).fetchone()
    cost = entry and entry["cost_usd"]
    key = f"07/failed/{index}/{entry['id'] if entry else uuid4().hex}"
    conn.execute(
        """
        INSERT INTO query_lesson_cache (key,payload) VALUES (%s,%s) ON CONFLICT DO NOTHING
    """,
        (key, Jsonb({"cost_usd": None if cost is None else str(cost), "total_ms": elapsed})),
    )


def revise(conn, ctx, index):
    lock(conn, f"turn/{index}")
    row = turn(conn, index, ctx)
    existing = conn.execute(
        TURN + " WHERE t.thread_id=%s AND t.attempt=%s", (row["thread_id"], row["attempt"] + 1)
    ).fetchone()
    if existing:
        return public_turn(existing)
    draft = generation.model_draft(
        row["question"],
        ctx.trace_id,
        prior=row["sql"],
        comment={"field": row["grade"]["field"], "意见": row["comment"]},
    )
    previous = conn.execute(
        "SELECT payload FROM query_lesson_cache WHERE key LIKE %s", (f"07/failed/{index}/%",)
    ).fetchall()
    if previous:
        charges = [r["payload"]["cost_usd"] for r in previous] + [draft["cost_usd"]]
        draft["cost_usd"] = sum(map(Decimal, charges)) if None not in charges else None
        draft["failed_retries"] = len(previous)
        draft["total_ms"] += sum(r["payload"]["total_ms"] for r in previous)
    return insert(
        conn,
        ctx,
        draft,
        question=row["question"],
        cutoff=row["effective_at"],
        thread=row["thread_id"],
        no=row["quiz_no"],
        run=row["quiz_run"],
        attempt=row["attempt"] + 1,
        note=row["comment"],
    )


def readonly_demo(ctx, identity="analyst"):
    # 固定的无命中更新独立于问数入口，权限若回退也不会改变真实数据。
    statement = (
        "UPDATE public.raw_announcements SET title='课堂测试' WHERE false"
        if identity == "analyst"
        else "UPDATE public.pit_buyback_events SET stage='课堂测试' WHERE false"
    )
    try:
        with db.session(ctx, identity=identity) as conn:
            conn.execute(statement)
    except psycopg.errors.InsufficientPrivilege as exc:
        return {"denied": True, "error": str(exc), "sql": statement}
    return {
        "denied": False,
        "error": "数据库接受了更新语句，命中零行。请主控检查账号权限。",
        "sql": statement,
    }
