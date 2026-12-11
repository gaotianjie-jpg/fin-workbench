"""课前逐题生成，成功一题提交一题。真实模型仅在缓存缺失时调用。"""

import argparse
from uuid import uuid4

from backend.common import db
from backend.common.context import RequestContext

from . import generation
from .plan import Plan, compile_plan
from .quiz import Q
from .service import lock, read_numbers


def prepare(kind, limit=10):
    ctx = RequestContext("research", None, uuid4().hex)
    for no, q in enumerate(Q[:limit], 1):
        if kind == "trap" and not q.trap:
            continue
        with db.session(ctx) as conn:
            lock(conn, generation.key(no, kind))
            if generation.cached(conn, no, kind):
                print(f"第 {no} 题已就绪，复用", flush=True)
                continue
            if kind == "model":
                draft = generation.model_draft(q.text, uuid4().hex)
                moment = conn.execute("SELECT app_as_of() AS t").fetchone()["t"]
                plan = Plan.model_validate(draft["plan"])
                answer, gold, _ = read_numbers(ctx, moment, plan, q.gold)
                print(
                    f"第 {no} 题草稿与标准口径{'相同' if plan == q.gold else '不同'}，"
                    f"计算结果{'相同' if answer == gold else '不同'}，标准答案 {gold}",
                    flush=True,
                )
            else:
                original = generation.cached(conn, no, "model")
                if not original:
                    raise SystemExit("请先执行 make lesson-07-prepare")
                draft = {**original, "source": "planted", "plan": q.trap.model_dump()}
            generation.save_cache(conn, no, kind, draft)
            print(f"第 {no} 题已保存", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["prepare", "setup", "answers"])
    parser.add_argument("--limit", type=int, choices=range(1, 11), default=10)
    args = parser.parse_args()
    if args.action == "answers":
        ctx = RequestContext("research", None, uuid4().hex)
        with db.session(ctx) as conn:
            cutoff = conn.execute("SELECT app_as_of() AS t").fetchone()["t"]
        for no, q in enumerate(Q, 1):
            print(
                no,
                q.text,
                compile_plan(q.gold, cutoff)["card"],
                read_numbers(ctx, cutoff, q.gold, None)[0],
            )
    else:
        prepare("model" if args.action == "prepare" else "trap", args.limit)


if __name__ == "__main__":
    main()
