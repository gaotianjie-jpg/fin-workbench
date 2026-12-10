"""小样本试抽：挑几份已有原件的回购公告，用指定提示词版本和路由抽一遍，报核对通过率和成本。

    python -m backend.extraction --prompt-version ref --limit 8
    python -m backend.extraction --prompt-version ref --ids 1221778728 1222447477 --out 明细.jsonl

样本按公告编号的散列排序取前 N 份，顺序固定又与时间无关。默认不入库。
"""

import argparse
import json
from statistics import mean

from backend.common import db, effects, llm

from .service import ExtractionUnavailable, extract_announcement

SAMPLE = """
    SELECT announcement_id FROM raw_announcements
    WHERE topic = 'share_buyback' AND sha256 IS NOT NULL AND NOT code_needs_review
    ORDER BY md5(announcement_id) LIMIT %s OFFSET %s
"""


def main():
    parser = argparse.ArgumentParser(description="用少量真实公告试抽，报核对通过率、token、费用和耗时。")
    parser.add_argument("--prompt-version", default="ref")
    parser.add_argument("--route", default=None, help="网关路由名，缺省用 BUYBACK_MODEL")
    parser.add_argument("--limit", type=int, default=8)
    parser.add_argument("--offset", type=int, default=0, help="跳过散列序里的前几份，换一批样本")
    parser.add_argument("--ids", nargs="*", help="指定公告编号，给了就不按散列取样")
    parser.add_argument("--save", action="store_true", help="核对全过的入库")
    parser.add_argument("--no-align", action="store_true", help="不做原句对齐，看模型原样的通过率")
    parser.add_argument("--out", help="逐份明细写到这个 JSONL 文件（含原句，放仓库外）")
    parser.add_argument("--record", action="store_true", help="把通过率、单份费用、耗时登记进 effect_metrics")
    parser.add_argument("--lesson", type=int, default=None)
    options = parser.parse_args()

    ids = options.ids
    if not ids:
        with db.connect() as conn:
            ids = [row["announcement_id"] for row in conn.execute(SAMPLE, (options.limit, options.offset))]
    done, skipped = [], 0
    sink = open(options.out, "a", encoding="utf-8") if options.out else None  # noqa: SIM115
    try:
        for announcement_id in ids:
            try:
                result = extract_announcement(
                    announcement_id, prompt_version=options.prompt_version, route=options.route,
                    save=options.save, purpose="extract_sample", align=not options.no_align,
                )
            except (ExtractionUnavailable, llm.LLMError) as exc:
                skipped += 1
                print(f"{announcement_id} 跳过：{getattr(exc, 'detail', exc)}", flush=True)
                continue
            done.append(result)
            fields = sum(v is not None for v in result.evidence.values())
            print(f"{announcement_id} {'通过' if result.verified else '不通过'} "
                  f"有值字段 {fields} 个，不通过 {len(result.reasons)} 处，对齐 {len(result.aligned)} 处 "
                  f"输入 {result.input_tokens} 输出 {result.output_tokens} token "
                  f"${result.cost_usd} {result.total_ms} 毫秒"
                  + ("".join(f"\n    {reason}" for reason in result.reasons)), flush=True)
            if sink:
                sink.write(json.dumps({**result.as_dict(), "raw": result.raw},
                                      ensure_ascii=False, default=str) + "\n")
                sink.flush()
    finally:
        if sink:
            sink.close()
    if not done:
        parser.exit(1, "一份也没抽成。\n")
    stats = summarize(done)
    count, route = stats["done"], done[0].route
    print(f"\n{options.prompt_version} / {route} / {done[0].model}：{count} 份，跳过 {skipped} 份")
    print(f"整份核对通过 {stats['passed']}/{count} = {stats['passed'] / count:.0%}"
          f"（模型原样、不做对齐 {stats['raw_passed']}/{count}）")
    if stats["filled"]:
        print(f"有值字段核对通过 {stats['good']}/{stats['filled']} = {stats['good'] / stats['filled']:.0%}")
    tokens = "token 数未知" if stats["input_avg"] is None else (
        f"输入 {stats['input_avg']:.0f} token，输出 {stats['output_avg']:.0f} token")
    cost = "费用未知" if stats["cost_avg"] is None else (
        f"${stats['cost_avg']:.5f}（有费用数据的 {stats['cost_known']}/{count} 份）")
    print(f"单份平均：{tokens}，{cost}，{stats['seconds_avg']:.1f} 秒")
    if options.record:
        version = f"{options.prompt_version}/{route}"
        common = {"version": version, "lesson": options.lesson, "sample_size": count}
        effects.record("extract", "整份核对通过率", round(100 * stats["passed"] / count, 1), unit="%", **common)
        if stats["filled"]:
            effects.record("extract", "字段核对通过率", round(100 * stats["good"] / stats["filled"], 1),
                           unit="%", **common)
        if stats["cost_avg"] is not None:
            # 样本量记的是有费用数据的份数，缺费用的不拿 0 充数。
            effects.record("extract", "单份费用", round(stats["cost_avg"], 6), unit="美元/份",
                           **{**common, "sample_size": stats["cost_known"]},
                           note=f"有费用数据的 {stats['cost_known']}/{count} 份")
        effects.record("extract", "单份耗时", round(stats["seconds_avg"], 2), unit="秒", **common)
        print("已登记进 effect_metrics。")


def summarize(done):
    """汇总一批抽取结果。费用和 token 的均值只在有数据的样本上算，并给出这样的样本有几份。"""
    costs = [float(r.cost_usd) for r in done if r.cost_usd is not None]
    counted = [r for r in done if r.input_tokens is not None and r.output_tokens is not None]
    return {
        "done": len(done),
        "passed": sum(r.verified for r in done),
        "raw_passed": sum(r.raw_verified for r in done),
        "filled": sum(v is not None for r in done for v in r.evidence.values()),
        "good": sum(bool(v and v.get("verified")) for r in done for v in r.evidence.values()),
        "cost_avg": mean(costs) if costs else None,
        "cost_known": len(costs),
        "input_avg": mean(r.input_tokens for r in counted) if counted else None,
        "output_avg": mean(r.output_tokens for r in counted) if counted else None,
        "tokens_known": len(counted),
        "seconds_avg": mean(r.total_ms for r in done) / 1000,
    }


if __name__ == "__main__":
    main()
