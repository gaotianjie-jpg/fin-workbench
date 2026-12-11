"""第八课的靶子装载、清除、规则差异与效果复算。"""

import argparse
import json

from backend.common import db

from . import future, rules


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["setup", "clear", "stats", "probe"])
    action = parser.parse_args().action
    identity = "analyst" if action == "stats" else "app"
    with db.session(as_of=future.CUTOFF if action == "probe" else None, identity=identity) as conn:
        if action == "setup":
            future.setup(conn)
            result = {"靶子数": conn.execute("SELECT count(*) AS n FROM lesson_future_targets").fetchone()["n"]}
        elif action == "clear":
            result = {"移除课堂靶子": conn.execute("DELETE FROM lesson_future_targets").rowcount}
        elif action == "stats":
            conn.execute("SET TRANSACTION READ ONLY")
            result = rules.stats(conn, full_catalog=True)
        else:
            result = future.probe(conn, future.CUTOFF)
    print(json.dumps(result, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
