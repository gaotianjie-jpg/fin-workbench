"""第 2 课课前准备：用备课的选项版提示词先抽几十份，事件雷达上有东西可查，并凑出一轮完整的回购。

    python -m backend.lab.prepare --limit 40 --round-size 8

- 随机样本按公告编号的散列取，顺序固定；已经用这版提示词入过库的跳过，所以可以重跑、断了接着跑。
- 再挑近一年带原件的回购公告最多的一家公司，把它最近的几份都抽了，核验页上能看到同一轮的各个版本。
- 会真调模型，每份约 0.0015 美元。核对全过的入库；学员自己的提示词（v1）不受影响。
"""

import argparse

from backend.common import db, llm
from backend.extraction import ExtractionUnavailable, extract_announcement

PENDING = """
    SELECT a.announcement_id FROM raw_announcements a
    WHERE a.topic = 'share_buyback' AND a.sha256 IS NOT NULL AND NOT a.code_needs_review
      AND NOT EXISTS (SELECT FROM fn_buyback_events_as_of(now()) e
                      WHERE e.announcement_id = a.announcement_id AND e.prompt_version = %(version)s)
"""
DONE = "SELECT count(DISTINCT announcement_id) AS n FROM fn_buyback_events_as_of(now()) WHERE prompt_version = %s"
BUSIEST = """
    SELECT security_code FROM raw_announcements
    WHERE topic = 'share_buyback' AND sha256 IS NOT NULL AND NOT code_needs_review
      AND announced_at >= now() - interval '12 months'
    GROUP BY security_code ORDER BY count(*) DESC, security_code LIMIT 1
"""


def main():
    parser = argparse.ArgumentParser(description="第 2 课课前：先抽一批回购事件入库，可重跑。")
    parser.add_argument("--prompt-version", default="ref-options")
    parser.add_argument("--route", default=None)
    parser.add_argument("--limit", type=int, default=40, help="随机样本要凑到多少份已入库")
    parser.add_argument("--round-size", type=int, default=8, help="同一家公司最近几份")
    options = parser.parse_args()
    version = options.prompt_version
    with db.connect() as conn:
        done = conn.execute(DONE, (version,)).fetchone()["n"]
        ids = [row["announcement_id"] for row in conn.execute(
            PENDING + " ORDER BY md5(a.announcement_id) LIMIT %(limit)s",
            {"version": version, "limit": max(0, options.limit - done)})]
        busiest = conn.execute(BUSIEST).fetchone()
        if busiest and options.round_size > 0:
            ids += [row["announcement_id"] for row in conn.execute(
                PENDING + " AND a.security_code = %(code)s ORDER BY a.announced_at DESC LIMIT %(limit)s",
                {"version": version, "code": busiest["security_code"], "limit": options.round_size})
                if row["announcement_id"] not in ids]
    print(f"已有 {done} 份用 {version} 抽过；这次要抽 {len(ids)} 份。", flush=True)
    stored = failed = 0
    cost = 0.0
    for number, announcement_id in enumerate(ids, 1):
        try:
            result = extract_announcement(announcement_id, prompt_version=version, route=options.route,
                                          save=True, purpose="lesson_prepare")
        except (ExtractionUnavailable, llm.LLMError) as exc:
            failed += 1
            print(f"[{number}/{len(ids)}] {announcement_id} 跳过：{getattr(exc, 'detail', exc)}", flush=True)
            continue
        stored += result.inserted
        cost += float(result.cost_usd or 0)
        print(f"[{number}/{len(ids)}] {announcement_id} "
              f"{'入库' if result.inserted else '核对不过，未入库' if not result.verified else '没有写入'}", flush=True)
    print(f"完成：新入库 {stored} 份，调用失败 {failed} 份，这次花了约 ${cost:.4f}。")


if __name__ == "__main__":
    main()
