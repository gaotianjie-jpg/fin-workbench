"""课前准备与每日调度共用网页的取数、开封和核验逻辑。"""

import argparse
import json
from datetime import date

from backend.common import db
from backend.predict import backtest, extract, live, memory, recompute, weights


def run(args):
    if args.action == "extract":
        return extract.prepare(version=args.version, route=args.route, dict_version=args.dictionary, dry_run=args.dry_run)
    if args.action == "memory":
        return memory.run_batch(
            limit=args.limit,
            repeats=args.repeats,
            route=args.route,
            batch=args.batch or memory.batch_name(args.pool, args.features),
            cutoff=args.cutoff,
            smoke=args.smoke,
            pool=args.pool,
            feature_set=args.features,
        )
    steps = {"prepare": ("split", "1", "5", "20"), "report": ("report",)}
    if args.action in steps:
        result = {}
        for step in steps[args.action]:
            with db.session() as conn:
                view = backtest.prepare(conn, pool=args.pool, feature_set=args.features, step=step)
                result[step] = {
                    "切分": view["split"]["id"],
                    "已完成期限及样本": {r["horizon"]: r["n"] for r in view["replay"]},
                    "报告编号": (view.get("report") or {}).get("run_id"),
                }
        return result
    with db.session() as conn:
        if args.action == "setup11":
            return live.setup_drill(conn, pool=args.pool, feature_set=args.features)
        if args.action == "open":
            return backtest.open_seal(conn, "research", pool=args.pool, feature_set=args.features)
        if args.action == "recompute":
            return recompute.replay(conn, args.pool, args.features)
        if args.action == "register":
            return live.register(conn, feature_set=args.features, route=args.route)
        if args.action == "checks":
            cached = backtest.dashboard(conn, args.pool, args.features)["checks"]
            return cached or backtest.destructive(conn, args.pool, args.features)
        if args.action == "weights":
            return weights.update(conn)
        if args.action == "check":
            return backtest.dashboard(conn, pool=args.pool, feature_set=args.features)
        return {
            "settle": live.settle,
            "verify": live.verify,
            "recheck": live.recheck,
            "drill": live.drill,
        }[args.action](conn)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        choices=[
            "prepare",
            "extract",
            "report",
            "memory",
            "register",
            "settle",
            "verify",
            "recheck",
            "setup11",
            "drill",
            "open",
            "weights",
            "check",
            "checks",
            "recompute",
        ],
    )
    parser.add_argument("--pool", choices=["first_plan", "all"], default="first_plan")
    parser.add_argument("--features", choices=["title", "extract"], default="title")
    parser.add_argument("--batch")
    parser.add_argument("--version", default="ref")
    parser.add_argument("--dictionary")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--cutoff", type=date.fromisoformat)
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--limit", type=int, default=6)
    parser.add_argument("--route", default="qwen-flash")
    parser.add_argument("--repeats", type=int, default=1)
    args = parser.parse_args()
    try:
        result = run(args)
    except ValueError as exc:
        parser.exit(2, f"{exc}\n")
    print(json.dumps(result, ensure_ascii=False, default=str))
    if (args.action in ("verify", "recompute") and not result["ok"]) or (
        args.action == "recheck" and result["mismatches"]
    ):
        parser.exit(1)


if __name__ == "__main__":
    main()
