"""各个子命令。每个 register_* 往命令行解析器上挂一个子命令，handler 返回退出码。"""

import os
from datetime import date
from pathlib import Path

from backend.common import db

from . import (
    cards,
    checks,
    compare,
    config,
    gold,
    runner,
    samples,
    selection,
    silver,
    strata,
    switch,
)
from .normalize import FIELD_LABELS


def money(value):
    return "未知" if value is None else f"${float(value):.4f}"


def measured(value, unit):
    return "未知" if value is None else f"{value:.0f} {unit}"


def duration(seconds):
    if seconds is None:
        return "未知"
    seconds = float(seconds)
    return f"{seconds / 60:.1f} 分钟" if seconds >= 90 else f"{seconds:.0f} 秒"


def print_summary(summary):
    done = summary["ok"] + summary["failed"] + summary["unavailable"]
    print(f"\n运行 {summary['run_id']}（{summary['status']}"
          + (f"：{summary['stop_reason']}" if summary["stop_reason"] else "") + "）"
          f" {summary['prompt_version']} / {summary['route']}{'（开思考）' if summary['thinking'] else ''}"
          f" / {summary['model'] or '模型未知'}")
    print(f"  共 {summary['total']} 份：成功 {summary['ok']}，失败 {summary['failed']}，"
          f"没法抽（没原件等）{summary['unavailable']}，还没跑 {summary['pending']}；已处理 {done}")
    if summary["ok"]:
        print(f"  整份核对通过 {summary['verified']}/{summary['ok']} = {summary['verify_rate']:.0%}")
        print(f"  单份平均：输入 {measured(summary['input_tokens_avg'], 'token')}（{summary['input_known']} 份），"
              f"输出 {measured(summary['output_tokens_avg'], 'token')}（{summary['output_known']} 份），"
              f"费用 {money(summary['cost_avg'])}（{summary['cost_known']}/{summary['ok']} 份）；"
              f"已知费用小计 {money(summary['cost_total'])}")
        print(f"  首字延迟（{summary['ttft_known']} 份）中位 {measured(summary['ttft_ms_p50'], '毫秒')} / "
              f"95 分位 {measured(summary['ttft_ms_p95'], '毫秒')}；总耗时（{summary['time_known']} 份）"
              f"中位 {measured(summary['total_ms_p50'], '毫秒')} / 95 分位 {measured(summary['total_ms_p95'], '毫秒')}")
    if summary["status"] != "finished" or summary["failed"]:
        print(f"  续跑：make extract-batch RESUME={summary['run_id']}")


def print_estimate(found, count, route):
    if found is None:
        print(f"估算：{route} 可用的费用或耗时样本不足，预计费用和耗时未知。加 PILOT=5 可先试跑再估。")
        return
    print(f"估算（按{found['basis']}）：{count} 份约 {money(found['cost_usd'])}，"
          f"约 {duration(found['seconds'])}（单份 {money(found['cost_per_doc_usd'])}、"
          f"{found['seconds_per_doc']:.1f} 秒）")


def progress_printer(every=10):
    def show(done, total, row):
        if done % every == 0 or done == total:
            print(f"  {done}/{total}", flush=True)
    return show


def extract_batch(options):
    if options.resume:
        run = runner.load_run(options.resume)
        print(f"续跑运行 {options.resume}（{run['sample_set']} / {run['prompt_version']} / {run['route']}）")
        print_summary(runner.execute(options.resume, progress=progress_printer()))
        return 0
    with db.connect() as conn:
        ids = runner.resolve_sample(options.set, conn)
    spec = runner.RunSpec(
        sample_set=options.set, prompt_version=options.prompt_version, route=options.route, ids=ids,
        thinking=options.thinking, dict_version=options.dict_version, concurrency=options.concurrency,
        save=options.save, label=options.label, purpose=options.purpose,
    )
    print(f"样本 {options.set}：{len(ids)} 份；提示词 {options.prompt_version}，路由 {options.route}"
          f"{'（开思考）' if options.thinking else ''}，并发 {options.concurrency}")
    known = {"route": options.route, "thinking": options.thinking,
             "prompt_version": options.prompt_version, "concurrency": options.concurrency}
    found = runner.estimate(len(ids), **known)
    if found is None and options.pilot and not options.dry_run:
        pilot = runner.RunSpec(**{**spec.__dict__, "ids": ids[:options.pilot], "label": "pilot",
                                  "sample_set": f"{options.set}（试跑）"})
        print(f"先试跑 {len(pilot.ids)} 份……")
        print_summary(runner.run(pilot))
        found = runner.estimate(len(ids), **known)
    print_estimate(found, len(ids), options.route)
    if options.dry_run:
        return 0
    if found is None and options.max_cost is not None:
        print(f"预计费用未知，无法核对 MAX_COST={options.max_cost} 美元，没有开跑。")
        return 2
    if found and options.max_cost is not None and found["cost_usd"] > options.max_cost:
        print(f"预计费用超过 MAX_COST={options.max_cost} 美元，没有开跑。")
        return 2
    run_id = runner.create_run(spec)
    print(f"运行编号 {run_id}，开始……", flush=True)
    summary = runner.execute(run_id, progress=progress_printer())
    print_summary(summary)
    return 0 if summary["status"] == "finished" else 1


def register_extract_batch(commands):
    parser = commands.add_parser("extract-batch", help="批量抽取：给样本集、提示词版本、路由")
    parser.add_argument("--set", default="20",
                        help="样本集：gold、silver、silver-holdout、pool[:N]、数量 N、all、ids:a,b")
    parser.add_argument("--prompt-version", default="ref")
    parser.add_argument("--route", default="buyback")
    parser.add_argument("--thinking", action="store_true")
    parser.add_argument("--dict-version", default="")
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--save", action="store_true", help="核对全过的写进 pit_buyback_events")
    parser.add_argument("--label", default="")
    parser.add_argument("--purpose", default=runner.PURPOSE)
    parser.add_argument("--resume", type=int, help="续跑这个编号的运行，只补没成功的")
    parser.add_argument("--dry-run", action="store_true", help="只估费用和时间，不跑")
    parser.add_argument("--pilot", type=int, default=0, help="没有可参考的样本时先真跑这么多份再估")
    parser.add_argument("--max-cost", type=float, help="预计费用超过这么多美元就不跑")
    parser.set_defaults(handler=extract_batch)


def percent(value):
    return "—" if value is None else f"{100 * value:.1f}%"


def print_coverage(found):
    print(f"\n按标题分层（考题只取 {found['before']} 之前挂网、已有原件的）：")
    print("| 层 | 全部回购公告 | 占比 | 已有原件 | 能进考题 |")
    print("|---|---|---|---|---|")
    for item in found["items"]:
        print(f"| {item['label']} | {item['total']} | {percent(item['total'] / found['total'])} "
              f"| {item['with_original']} | {item['eligible']} |")
    print(f"标题规则归进七个有名字的层的有 {found['named']} 份，占 {percent(found['named_share'])}；"
          f"其余 {found['total'] - found['named']} 份归“其他”。")


def coverage(options):
    print_coverage(samples.coverage(before=options.before))
    return 0


def print_silver(stats):
    print(f"\n银标：送抽 {stats['sent']} 份 → 主力核对全过 {stats['main_verified']} 份 → "
          f"两家都核对全过 {stats['both_verified']} 份 → 逐字段一致 {stats['agreed_count']} 份，"
          f"通过率 {percent(stats['pass_rate'])}")
    print(f"  入库银标 {stats['silver_total']} 份：日常 {stats['daily']}，留出 {stats['holdout']}；"
          f"两次运行合计 {money(stats['cost_usd'])}（{stats['cost_known']}/{stats['cost_calls']} 次调用有费用数据）")
    worst = sorted(stats["differs"], key=lambda item: -item["count"])[:3]
    print("  两家都过了核对却不一致，最常见在：" + "、".join(f"{i['label']} {i['count']} 次" for i in worst))


def prepare_03(options):
    """第 3 课课前批处理：抽金标、预填、排候选池、生成银标。每一步都可重跑，做过的不重做。"""
    found = samples.coverage(before=options.before)
    print_coverage(found)
    drawn = samples.draw_gold(seed=options.seed, before=options.before)
    print(f"\n金标 {len(drawn['items'])} 份（种子 {options.seed}，{'新抽' if drawn['created'] else '已有，没有重抽'}）：")
    for code in strata.ORDER:
        count = sum(item["stratum"] == code for item in drawn["items"])
        if count or drawn["shortfall"].get(code):
            short = drawn["shortfall"].get(code)
            print(f"  {strata.LABELS[code]}：{count} 份" + (f"（原件不够，缺 {short} 份）" if short else ""))
    pool = samples.draw_pool(size=options.pool_size, seed=options.seed, before=options.before)
    print(f"银标候选池 {pool['size']} 份（按随机序，不含金标和“其他”层）")
    if options.dry_run:
        for route, count, what in ((options.prefill_route, len(drawn["items"]), "金标预填"),
                                   (options.main_route, options.target, f"银标主力（按 {options.target} 份算下限，实际份数 = 目标 ÷ 通过率）")):
            print(f"{what}：", end="")
            print_estimate(runner.estimate(count, route=route, prompt_version=options.prompt_version,
                                           concurrency=options.concurrency), count, route)
        return 0
    filled = gold.prefill(route=options.prefill_route, prompt_version=options.prompt_version,
                          dict_version=options.dict_version, concurrency=options.concurrency,
                          progress=progress_printer())
    print_summary(filled)
    print(f"金标预填 {filled['prefilled']} / {len(drawn['items'])} 份")
    if options.target > 0:
        stats = silver.generate(
            target=options.target, main_route=options.main_route, second_route=options.second_route,
            prompt_version=options.prompt_version, dict_version=options.dict_version,
            concurrency=options.concurrency, max_candidates=options.max_candidates, seed=options.seed,
            progress=lambda stage, done, total: (done % 20 == 0 or done == total)
            and print(f"  {stage} {done}/{total}", flush=True))
        print_silver(stats)
        if stats["stopped"]:
            print(f"没跑完：{stats['stopped']}。再跑一次本命令接着来。")
            return 1
        if stats["agreed_count"] < options.target:
            print(f"候选用完了也只凑到 {stats['agreed_count']} 份，没到目标 {options.target}。"
                  "调大 MAX_CANDIDATES 或 POOL 再跑。")
    print("\n下一步：make lesson-03-setup（埋错例）。")
    return 0 if filled["prefilled"] == len(drawn["items"]) else 1


def setup_03(options):
    """第 3 课装靶子：在金标预填里埋错例。埋过就不再埋。"""
    with db.connect() as conn:
        gold_count = conn.execute("SELECT count(*) AS n FROM eval_set_items WHERE set_name = 'gold'").fetchone()["n"]
        filled = conn.execute("SELECT count(*) AS n FROM eval_gold_prefill").fetchone()["n"]
    if not gold_count or filled < gold_count:
        print(f"金标预填还没齐（{filled}/{gold_count}），先跑 make lesson-03-prepare。")
        return 1
    try:
        planted = gold.plant_traps(seed=options.seed, count=options.traps)
    except gold.GoldError as exc:
        print(exc.detail)
        return 1
    with db.connect() as conn:
        kinds = conn.execute("SELECT trap_type, count(*) AS n FROM eval_gold_traps GROUP BY 1 ORDER BY 1").fetchall()
    print(f"埋了 {planted['planted']} 处错格（{'这次新埋' if planted['created'] else '之前埋好的，没有动'}）："
          + "、".join(f"{gold.TRAP_LABELS.get(k['trap_type'], k['trap_type'])} {k['n']} 格" for k in kinds))
    print("位置只记在 eval_gold_traps 表里，核完之前页面上看不到。")
    return 0


def card_text(card):
    """成绩单的文字版。"""
    lines = [(f"成绩单 #{card['id']}：提示词 {card['prompt_version']} / {card['route']}"
             f"{'（开思考）' if card['thinking'] else ''} / {card['model'] or '模型未知'}")]
    lines += ["| 考题 | 份数 | 抽得准 | 抽得全 | F1 | 整份核对通过率 |", "|---|---|---|---|---|---|"]
    for name, label in (("gold", "金标"), ("silver", "银标（日常）")):
        part = card[name]
        if part:
            o = part["overall"]
            lines.append(f"| {label} | {part['docs']} | {percent(o['precision'])} | {percent(o['recall'])} "
                         f"| {percent(o['f1'])} | {percent(part['verify_rate'])} |")
        else:
            lines.append(f"| {label} | 0 | — | — | — | — |")
    timing = card["timing"]
    lines.append(f"金标分减银标分：{'—' if card['gap'] is None else f'{100 * card['gap']:+.1f} 个百分点'}；"
                 f"致命 {card['levels']['fatal']} 条、严重 {card['levels']['serious']} 条、"
                 f"一般 {card['levels']['minor']} 条，加权错误分 {card['weighted']}")
    lines.append(f"单份费用 {money(timing['cost_per_doc_usd'])}（{timing['cost_known']}/{timing['docs']} 份有费用数据），"
                 f"一年 {card['yearly_docs']} 份约 {money(card['yearly_cost_usd'])}；"
                 f"首字延迟 中位 {timing['ttft_ms_p50'] or 0:.0f} / 95 分位 {timing['ttft_ms_p95'] or 0:.0f} 毫秒，"
                 f"总耗时 中位 {timing['total_ms_p50'] or 0:.0f} / 95 分位 {timing['total_ms_p95'] or 0:.0f} 毫秒；"
                 f"失败率 {percent(timing['fail_rate'])}")
    if card["gold"]:
        lines += ["", "金标逐字段：", "| 字段 | 抽得准 | 抽得全 | F1 | 对 | 填错 | 漏抽 |", "|---|---|---|---|---|---|---|"]
        for name, part in card["gold"]["fields"].items():
            lines.append(f"| {FIELD_LABELS[name]} | {percent(part['precision'])} | {percent(part['recall'])} "
                         f"| {percent(part['f1'])} | {part['tp']} | {part['fp']} | {part['fn']} |")
    lines += ["", *[f"注：{note}" for note in card["notes"]]]
    return "\n".join(lines)


def evaluate(options):
    """一键测基线：金标加日常银标各跑一遍，出成绩单并登记效果数字。"""
    config.check_route(options.route)
    card = cards.baseline(
        options.prompt_version, route=options.route, thinking=options.thinking, fresh=options.fresh,
        dict_version=options.dict_version, concurrency=options.concurrency, lesson=options.lesson,
        progress=lambda name, done, total: (done % 20 == 0 or done == total)
        and print(f"  {name} {done}/{total}", flush=True))
    print(card_text(card))
    if card["stopped"]:
        print(f"没跑完：{card['stopped']}。再跑一次本命令接着来。")
        return 1
    return 0


def _common(parser):
    parser.add_argument("--seed", type=int, default=samples.DEFAULT_SEED)
    parser.add_argument("--before", type=date.fromisoformat, default=samples.DEFAULT_BEFORE,
                        help="只抽这一天之前挂网的公告")
    parser.add_argument("--concurrency", type=int, default=4)


def register_lesson_03(commands):
    parser = commands.add_parser("coverage", help="按标题分层，各层有多少份")
    _common(parser)
    parser.set_defaults(handler=coverage)
    parser = commands.add_parser("prepare-03", help="第 3 课课前批处理：抽金标、预填、生成银标")
    _common(parser)
    parser.add_argument("--prompt-version", default="ref")
    parser.add_argument("--dict-version", default="",
                        help="字段字典版本；不给就用这版提示词配的那一版。要和学员被测的提示词用同一版")
    parser.add_argument("--prefill-route", default=config.MAIN_ROUTE)
    parser.add_argument("--main-route", default=config.MAIN_ROUTE)
    parser.add_argument("--second-route", default=config.SECOND_ROUTE)
    parser.add_argument("--target", type=int, default=200, help="要多少份银标；0 表示这次不生成银标")
    parser.add_argument("--pool-size", type=int, default=2000)
    parser.add_argument("--max-candidates", type=int, help="最多送抽多少份候选")
    parser.add_argument("--dry-run", action="store_true", help="只抽样和估费用，不调模型")
    parser.set_defaults(handler=prepare_03)
    parser = commands.add_parser("setup-03", help="第 3 课装靶子：在金标预填里埋错例")
    parser.add_argument("--seed", type=int, default=samples.DEFAULT_SEED)
    parser.add_argument("--traps", type=int, default=8)
    parser.set_defaults(handler=setup_03)
    parser = commands.add_parser("eval", help="一键测基线：金标加银标，出成绩单")
    parser.add_argument("--prompt-version", default="v1")
    parser.add_argument("--route", default=config.MAIN_ROUTE)
    parser.add_argument("--thinking", action="store_true")
    parser.add_argument("--fresh", action="store_true", help="不接着用已有的运行，重新真跑一遍")
    parser.add_argument("--dict-version", default="", help="字段字典版本；不给就用这版提示词配的那一版")
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--lesson", type=int, default=3)
    parser.set_defaults(handler=evaluate)


def stage_printer():
    def show(stage, done, total):
        if done % 10 == 0 or done == total:
            print(f"  {stage} {done}/{total}", flush=True)
    return show


def print_checks(found):
    summary = found["summary"]
    print(f"\n第 {found['batch_id']} 批核查：提示词 {found['prompt_version']} / {found['route']}，{summary['docs']} 份，"
          f"评委 {found['judge_route']}（{summary['judge_model'] or '模型未知'}）")
    print(f"单份抽取本身 {money(summary['base']['cost_per_doc_usd'])}、{summary['base']['seconds_per_doc'] or 0:.1f} 秒")
    print("| 核查 | 查了几格 | 标可疑 | 每份多花的钱 | 每份多花的时间 |")
    print("|---|---|---|---|---|")
    for check in summary["checks"].values():
        seconds = check["extra_seconds_per_doc"]
        print(f"| {check['label']} | {check['tested']} | {check['flagged']} | {money(check['extra_cost_per_doc_usd'])} "
              f"| {'—' if seconds is None else f'{seconds:.3f} 秒'} |")
    for name, label in (("paraphrase", "换说法后输出不变的比例"), ("twice", "跑两遍输出不变的比例")):
        stable = summary["stable"][name]
        print(f"{label}：{percent(stable['rate'])}（{stable['unchanged']}/{stable['cells']} 格）")


def print_bias(found):
    print(f"\n评委偏不偏（第 {found['batch_id']} 批，{found['summary']['docs']} 份金标）：")
    print("| 评委 | 被评的答案 | 关系 | 评委判对的比例 | 实际对的比例 | 漏放 | 误报 |")
    print("|---|---|---|---|---|---|---|")
    for row in found["summary"]["matrix"]:
        print(f"| {row['judge']} | {row['author']} | {'自己家' if row['same_family'] else '别家'} "
              f"| {percent(row['pass_rate'])} | {percent(row['true_rate'])} | {row['missed']} | {row['false_alarm']} |")


def prepare_04(options):
    """第 4 课课前批处理：对一批新公告跑四种核查（学员上课时对着这一批判对错），再跑评委偏差演示。"""
    found = checks.run_checks(
        prompt_version=options.prompt_version, route=options.route, sample=options.sample, size=options.size,
        judge_route=options.judge_route, concurrency=options.concurrency, progress=stage_printer())
    print_checks(found)
    if found["stopped"]:
        print(f"没跑完：{found['stopped']}。再跑一次本命令接着来。")
        return 1
    if options.skip_bias:
        return 0
    authors = options.bias_authors.split(",")
    run_ids = []
    for route in authors:
        card = cards.baseline(options.prompt_version, route=route, lesson=None, sets=("gold",),
                              concurrency=options.concurrency,
                              progress=lambda name, done, total, route=route: (done % 10 == 0 or done == total)
                              and print(f"  {route} 抽金标 {done}/{total}", flush=True))
        if card["stopped"]:
            print(f"{route} 没抽完：{card['stopped']}。再跑一次本命令接着来。")
            return 1
        run_ids.append(card["gold_run_id"])
    bias = checks.judge_bias(author_runs=run_ids, judges=authors, limit=options.bias_limit,
                             concurrency=options.concurrency, progress=stage_printer())
    print_bias(bias)
    return 1 if bias["stopped"] else 0


def register_lesson_04(commands):
    parser = commands.add_parser("prepare-04", help="第 4 课课前批处理：四种自动核查和评委偏差演示")
    parser.add_argument("--prompt-version", default="v1")
    parser.add_argument("--route", default=config.MAIN_ROUTE)
    parser.add_argument("--sample", choices=("new", "gold"), default="new")
    parser.add_argument("--size", type=int, default=10)
    parser.add_argument("--judge-route", help="评委用哪条路由；缺省选另一家的便宜档")
    parser.add_argument("--bias-authors", default=f"{config.MAIN_ROUTE},{config.SECOND_ROUTE}",
                        help="评委偏差演示里互评的几条路由，逗号分隔")
    parser.add_argument("--bias-limit", type=int, default=20)
    parser.add_argument("--skip-bias", action="store_true")
    parser.add_argument("--concurrency", type=int, default=4)
    parser.set_defaults(handler=prepare_04)


def report_dir():
    """带数字的报告放仓库外。在后端容器里跑时放进挂出来的数据目录（宿主机上是
    ~/.fin-workbench-data/archive/reports/02-evals），否则放 ~/.fin-workbench-data/reports/02-evals。"""
    base = os.getenv("FW_REPORTS_DIR")
    if not base and os.getenv("DATA_DIR"):
        base = str(Path(os.environ["DATA_DIR"]) / "reports" / "02-evals")
    folder = Path(base or Path.home() / ".fin-workbench-data" / "reports" / "02-evals")
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def eval_compare(options):
    """改动前后对比：两版都测到（测过的不重跑），出一张 Markdown 对比表。"""
    config.check_route(options.route)
    if options.no_run:
        result = compare.compare(options.base, options.new, route=options.route, thinking=options.thinking)
    else:
        result = compare.run_compare(options.base, options.new, route=options.route, thinking=options.thinking,
                                     rerun_base=options.rerun_base, concurrency=options.concurrency,
                                     progress=stage_printer())
    if result["missing"]:
        print("还没测过：" + "、".join(result["missing"]) + "。去掉 --no-run 让本命令去测。")
        return 1
    print(result["markdown"])
    target = Path(options.out) if options.out else report_dir() / f"eval-compare-{options.base}-{options.new}.md"
    target.write_text(result["markdown"], encoding="utf-8")
    print(f"对比表已写到 {target}")
    print("贴进合并请求（在宿主机上）：scripts/post_eval_compare.sh <合并请求号>")
    if result.get("stopped"):
        print(f"注意，有没跑完的：{result['stopped']}。再跑一次本命令接着来。")
        return 1
    return 0


def register_lesson_05(commands):
    parser = commands.add_parser("eval-compare", help="改动前后对比，出 Markdown 表")
    parser.add_argument("--base", required=True, help="改之前的提示词版本")
    parser.add_argument("--new", required=True, help="改之后的提示词版本")
    parser.add_argument("--route", default=config.MAIN_ROUTE)
    parser.add_argument("--thinking", action="store_true")
    parser.add_argument("--rerun-base", action="store_true", help="把改之前那版再真跑一遍，量两遍之间的波动")
    parser.add_argument("--no-run", action="store_true", help="只用已有的成绩，不调模型")
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--out", help="对比表写到哪个文件；缺省写到仓库外的报告目录")
    parser.set_defaults(handler=eval_compare)


def switch_main_model(options):
    """把网关配置里 buyback 指到候选路由现在指的那一款。只改一行；让网关重新读配置由 make 目标做。"""
    try:
        done = switch.switch_file(options.config, options.route, dry_run=options.dry_run)
    except (switch.SwitchError, OSError) as exc:
        print(f"没有换：{exc}")
        return 2
    if not done["changed"]:
        print(f"buyback 已经指向 {done['new']}，配置没有动。")
        return 0
    print(f"{done['path']} 第 {done['line']} 行：model: {done['old']} → {done['new']}"
          + ("（只是预演，没有写文件）" if options.dry_run else ""))
    print("只改了这一行。网关重新读配置之后，程序不用动，重跑基线：make eval VERSION=<提示词版本>")
    return 0


def register_switch(commands):
    parser = commands.add_parser("switch-main-model", help="换主力模型：只改网关配置里 buyback 的 model 一行")
    parser.add_argument("--route", required=True, help="候选路由名，如 qwen-flash、deepseek-pro")
    parser.add_argument("--config", default="infra/litellm/config.yaml")
    parser.add_argument("--dry-run", action="store_true", help="只说会改成什么，不写文件")
    parser.set_defaults(handler=switch_main_model)


def prepare_06(options):
    """第 6 课课前批处理：让候选模型各跑几遍，出选型对比表。可续跑。"""
    keys = options.candidates.split(",") if options.candidates else list(config.CANDIDATE)
    with db.connect() as conn:
        gold_docs = conn.execute("SELECT count(*) AS n FROM eval_set_items WHERE set_name = 'gold'").fetchone()["n"]
        silver_docs = min(options.silver_limit, conn.execute(
            "SELECT count(*) AS n FROM eval_silver WHERE split = 'daily'").fetchone()["n"])
        calls = gold_docs * options.runs + silver_docs
        costs = []
        print(f"每个候选 {calls} 次调用（金标 {gold_docs} 份 × {options.runs} 遍，加银标 {silver_docs} 份）：")
        for key in keys:
            candidate = config.CANDIDATE[key]
            found = runner.estimate(calls, route=candidate["route"], thinking=candidate["thinking"],
                                    prompt_version=options.prompt_version, concurrency=options.concurrency, conn=conn)
            if found:
                costs.append(found["cost_usd"])
            print(f"  {candidate['label']}：", end="")
            print_estimate(found, calls, candidate["route"])
    print(f"可估费用的候选 {len(costs)}/{len(keys)} 个，合计约 {money(sum(costs) if costs else None)}。")
    if options.dry_run:
        return 0
    found = selection.run_selection(
        options.prompt_version, candidates=keys, runs=options.runs, silver_limit=options.silver_limit,
        concurrency=options.concurrency, fresh=options.fresh, progress=stage_printer())
    print()
    print(found["markdown"])
    target = report_dir() / f"selection-{options.prompt_version}.md"
    target.write_text(found["markdown"], encoding="utf-8")
    print(f"选型评估表已写到 {target}")
    if found["stopped"]:
        print(f"没跑完：{found['stopped']}。再跑一次本命令接着来。")
        return 1
    return 0


def register_lesson_06(commands):
    parser = commands.add_parser("prepare-06", help="第 6 课课前批处理：候选模型各跑几遍，出选型对比")
    parser.add_argument("--prompt-version", default="v2")
    parser.add_argument("--candidates", help="候选的代号，逗号分隔；缺省全部：" + ",".join(config.CANDIDATE))
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--silver-limit", type=int, default=50, help="银标跑前多少份；0 表示不跑银标")
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--dry-run", action="store_true", help="只估费用，不跑")
    parser.add_argument("--fresh", action="store_true", help="同样参数跑完过也从头真跑一次")
    parser.set_defaults(handler=prepare_06)


COMMANDS = [register_extract_batch, register_lesson_03, register_lesson_04, register_lesson_05,
            register_switch, register_lesson_06]
