"""重放冻结的课前回答，按抽取时使用的字段字典重新对照原件再入库。"""

import argparse
import json
from pathlib import Path

from backend.common import db
from backend.extraction import dictionary as dictionaries
from backend.extraction.pages import load_announcement, read_pages
from backend.extraction.service import save_checked


def samples(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def load(conn, path):
    entered = available = 0
    rejected = {}
    conn.execute("SELECT pg_advisory_xact_lock(409,9)")
    cutoff = conn.execute("SELECT app_as_of() AS t").fetchone()["t"]
    for row in samples(path):
        key = row["announcement_id"]
        item = load_announcement(key, conn)
        if (not item or item["available_at"] > cutoff or item["topic"] != "share_buyback"
                or item["code_needs_review"]):
            raise ValueError(f"靶子 {key} 缺少当时可见且已核实的回购目录")
        # 字典版本字段上线前的冻结回答都按 v0 抄原文，不随今天的提示词绑定变化。
        dictionary = dictionaries.get(row.get("dictionary_version", dictionaries.BASE), conn=conn)
        answer = row.get("raw")
        if answer is None:
            # 早先只导出了证据的快照也可重放，所有位置都按当前原件重算。
            answer = {
                field: None if value is None else {k: value[k] for k in ("value", "page", "quote")}
                for field, value in row["evidence"].items()
            }
        pages = read_pages(item)
        aligned, changed = dictionaries.align(pages, answer, dictionary)
        checked = dictionaries.check(pages, aligned, dictionary)
        if not checked.passed or not row.get("model"):
            rejected[key] = checked.reasons or ["缺少实际模型名"]
            continue
        for field in changed:
            checked.evidence[field]["aligned"] = True
        saved = save_checked(conn, checked, announcement_id=key, security_code=item["security_code"],
                             prompt_version=row["prompt_version"], model=row["model"],
                             dictionary_version=dictionary.version)
        entered += saved is not None
        available += saved is None
    if not entered + available:
        raise ValueError(f"靶子文件内没有可入库的抽取：{rejected}")
    return {"已在库": available, "本次装载": entered, "未装载": rejected}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--path", type=Path, default=Path.home() / ".fin-workbench-data/reports/04/ref-sample.jsonl"
    )
    parser.add_argument("--ids", action="store_true", help="输出这批公告编号，供共享批量运行器使用")
    args = parser.parse_args()
    if args.ids:
        ids = list(dict.fromkeys(row["announcement_id"] for row in samples(args.path)))
        if not ids:
            parser.error("没有样本编号")
        print(",".join(ids))
    else:
        with db.session() as conn:
            print(load(conn, args.path))
