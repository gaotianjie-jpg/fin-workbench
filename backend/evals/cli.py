"""各个子命令。每个 register_* 往命令行解析器上挂一个子命令，handler 返回退出码。"""

from backend.common import db

from . import runner


def money(value):
    return "未知" if value is None else f"${float(value):.4f}"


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
        print(f"  单份平均：输入 {summary['input_tokens_avg'] or 0:.0f} token，"
              f"输出 {summary['output_tokens_avg'] or 0:.0f} token，{money(summary['cost_avg'])}"
              f"（{summary['cost_known']}/{summary['ok']} 份有费用数据）；合计 {money(summary['cost_total'])}")
        print(f"  首字延迟 中位 {summary['ttft_ms_p50'] or 0:.0f} 毫秒 / 95 分位 {summary['ttft_ms_p95'] or 0:.0f} 毫秒；"
              f"总耗时 中位 {summary['total_ms_p50'] or 0:.0f} 毫秒 / 95 分位 {summary['total_ms_p95'] or 0:.0f} 毫秒")
    if summary["status"] != "finished" or summary["failed"]:
        print(f"  续跑：make extract-batch RESUME={summary['run_id']}")


def print_estimate(found, count, route):
    if found is None:
        print(f"估算：{route} 还没有跑过的样本可参考。加 PILOT=5 先真跑 5 份再估。")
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


COMMANDS = [register_extract_batch]
