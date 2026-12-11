"""从目录找同证券的修订和原方案；按原件独立核过的金额准备三个课堂回放案例。"""

import argparse
import fcntl
import hashlib
import json
import os
import re
from collections import defaultdict
from datetime import timedelta
from pathlib import Path

from backend.common import db, prompts
from backend.evals import runner
from backend.extraction import dictionary as dictionaries
from backend.extraction import load_announcement, read_pages
from backend.extraction.service import verify_response

from .chains import score

REPORTS = Path.home() / ".fin-workbench-data/reports/03"
PURPOSE = "lesson08_prepare"
# 备课者从两份 PDF 的资金总额及董事会首次通过日期独立核定。所有数字以元记。
# 路由为备课实测逐字核验通过的一次，原文、模型原样回答及费用只在仓库外保存。
REFERENCES = (
    ("605169.SH", "2023-12-10", "1218572887", "1219186015", 20_000_000, 40_000_000,
     "qwen-flash", "qwen-flash"),
    ("688298.SH", "2024-02-07", "1219121588", "1219920411", 50_000_000, 250_000_000,
     "qwen-flash", "buyback"),
    ("688507.SH", "2024-02-05", "1219099099", "1219622497", 20_000_000, 50_000_000,
     "buyback-deepseek", "qwen-flash"),
)
CORRECTION = re.compile("更正|补充|修订")
# 另外六份经原件核对的公告，供第 7 课区分进展、终止、空值及首次预案年份。
# 深天马同一轮含一份方案及三次进展；注销限制性股票的公告没有二级市场回购金额。
QUERY_SAMPLE = (
    ("1223099982", "buyback"),
    ("1224386806", "buyback"),
    ("1224702518", "qwen-flash"),
    ("1224838744", "qwen-flash"),
    ("1224131061", "qwen-flash"),
    ("1222223044", "qwen-flash"),
)
PLAN = re.compile("预案|方案|报告书")


def write_report(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_suffix(f".{os.getpid()}.tmp")
    pending.write_text(json.dumps(data, default=str, ensure_ascii=False, indent=2))
    pending.replace(path)


def restore_original(aid, route, dictionary, prompt):
    """旧备课档留的是网关原始回答。只在原件、提示词和原字典都能对应时重新核对。"""
    item = load_announcement(aid)
    if not item or not item["sha256"]:
        raise ValueError(f"{aid} 原件缺失")
    fingerprint = hashlib.sha256((item["sha256"] + prompt + route).encode()).hexdigest()
    path = REPORTS / "originals" / f"{aid}-{fingerprint[:16]}.json"
    if not path.exists():
        return False
    data = json.loads(path.read_text())
    if (data.get("announcement_id") != aid or data.get("prompt_version") != "ref"
            or data.get("route") != route or not data.get("raw")
            or data.get("dictionary_version", dictionaries.BASE) != dictionary.version):
        return False
    model = data.get("model")
    # 旧底座在实际模型未知时会拿路由名顶替；未能证实来源的历史回答交给批量运行器重抽。
    if not model or ("dictionary_version" not in data and model == route):
        return False
    result = verify_response(read_pages(item), data["raw"], dictionary=dictionary,
                             announcement_id=aid, security_code=item["security_code"],
                             prompt_version="ref", model=model, route=route, save=True)
    return result.verified and (result.inserted or result.stored is not None)


def extract_batch(ids, route, *, require_all):
    if not ids:
        return
    ids = sorted(set(ids))
    digest = hashlib.sha256("\n".join(ids).encode()).hexdigest()
    dictionary = dictionaries.for_prompt("ref")
    group_id = f"lesson08-{digest}" if require_all else "lesson08-correction-candidates"
    spec = runner.RunSpec(sample_set="lesson08", ids=ids, prompt_version="ref", route=route,
                          group_id=group_id, label=f"{route}/{dictionary.version}",
                          dict_version=dictionary.version, save=True, purpose=PURPOSE, temperature=0)
    if not require_all:
        # 后续补到原件时追加到原批次，只处理新来的和原先失败的公告。
        previous = runner.find_run(spec.group_id, spec.label)
        if previous is not None:
            runner.add_items(previous, ids)
    result = runner.run(spec)
    print(f"抽取批次 {result['run_id']}：{result['status']}，原句核过 "
          f"{result['verified']}/{result['total']}，缺件 {result['unavailable']}，"
          f"失败 {result['failed']}。", flush=True)
    if result["status"] != "finished" or result["failed"]:
        raise ValueError(result["stop_reason"] or "批次有失败，重跑课前准备命令可续跑")
    if require_all:
        with db.connect() as conn:
            missing = conn.execute("""
                SELECT i.announcement_id, i.status, i.problems, i.error
                FROM eval_run_items i
                WHERE i.run_id = %s AND (i.verified IS NOT TRUE OR i.model IS NULL OR NOT EXISTS
                    (SELECT 1 FROM fn_buyback_event_stored(i.announcement_id, %s, i.model)))
                ORDER BY i.announcement_id
            """, (result["run_id"], "ref")).fetchall()
        if missing:
            raise ValueError(f"以下课堂样本未通过核验入库：{missing}")


def prepare_samples(requests):
    dictionary = dictionaries.for_prompt("ref")
    prompt = prompts.get("buyback_extract", "ref").body
    pending = defaultdict(list)
    for aid, route in requests:
        if not restore_original(aid, route, dictionary, prompt):
            pending[route].append(aid)
    for route, ids in pending.items():
        extract_batch(ids, route, require_all=True)


def discover(conn):
    rows = conn.execute("""
        SELECT announcement_id, security_code, title, available_at, sha256 IS NOT NULL AS archived
        FROM lesson_announcements
        WHERE topic='share_buyback' AND title ~ '更正|补充|修订|预案|方案|报告书'
        ORDER BY available_at, announcement_id
    """).fetchall()
    earlier = defaultdict(list)
    candidates = {}
    missing = set()
    for row in rows:
        code = row["security_code"]
        aid = row["announcement_id"]
        if CORRECTION.search(row["title"]):
            # 标题命中仅作为候选；保持一年的同证券原方案备选，不据此认定同一轮。
            cutoff = row["available_at"] - timedelta(days=366)
            previous = [old for old in earlier[code] if cutoff <= old["available_at"] < row["available_at"]]
            candidates[aid] = {"security_code": code, "archived": row["archived"],
                               "old_ids": [old["announcement_id"] for old in previous]}
            missing.update(old["announcement_id"] for old in [row, *previous] if not old["archived"])
        elif PLAN.search(row["title"]):
            earlier[code].append(row)
    return candidates, sorted(missing)


def register(conn, reference):
    code, plan, old_id, new_id, old, new, *_ = reference
    source = conn.execute("""
        SELECT p.available_at < n.available_at AS ordered
        FROM lesson_announcements p JOIN lesson_announcements n USING (security_code)
        WHERE p.announcement_id=%s AND n.announcement_id=%s AND p.security_code=%s
    """, (old_id, new_id, code)).fetchone()
    if not source or not source["ordered"]:
        raise ValueError("对照原件的证券或先后时间不符")
    conn.execute("""
        INSERT INTO lesson_correction_cases
            (security_code, first_plan_date, old_id, new_id, field, old_value, new_value)
        VALUES (%s,%s,%s,%s,'amount_lower',%s,%s) ON CONFLICT DO NOTHING
    """, (code, plan, old_id, new_id, old, new))
    saved = conn.execute("""
        SELECT 1 FROM lesson_correction_cases
        WHERE new_id=%s AND old_id=%s AND security_code=%s AND first_plan_date=%s
          AND field='amount_lower' AND old_value=%s AND new_value=%s
    """, (new_id, old_id, code, plan, old, new)).fetchone()
    if not saved:
        raise ValueError("该修订已有不同的原件对照，核实后再备课")


def prepare(target, route=None, all_candidates=False):
    with db.session() as conn:
        candidates, missing = discover(conn)
    write_report(REPORTS / "correction-candidates.json", candidates)
    write_report(REPORTS / "missing-originals.json", missing)
    print(f"目录命中 {len(candidates)} 份修订候选，原件待补 {len(missing)} 个编号", flush=True)
    if all_candidates:
        ids = {aid for key, value in candidates.items() for aid in [key, *value["old_ids"]]}
        extract_batch(ids.difference(missing), route or "buyback", require_all=False)
    requests = []
    for ref in REFERENCES[:target]:
        _, _, old_id, new_id, _, _, old_route, new_route = ref
        if old_id not in candidates.get(new_id, {}).get("old_ids", []) or {old_id, new_id}.intersection(missing):
            raise ValueError(f"请核对目录并补齐 {old_id}、{new_id} 的原件；见缺件明细")
        # 先锁定独立对照；读数不对也进入分母，不按查询结果挑选案例。
        with db.session() as conn:
            register(conn, ref)
        requests.extend([(old_id, route or old_route), (new_id, route or new_route)])
    prepare_samples(requests)
    with db.session() as conn:
        result = score(conn)
    print(json.dumps(result, ensure_ascii=False))
    if any(r["right"] != r["total"] or r["total"] < target for r in result.values()):
        raise ValueError("更正前后有回放未读到原件对照的编号与金额，已登记实测比例")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ids", nargs="+", help="只处理指定目录编号，可断点续跑")
    parser.add_argument("--query-sample", action="store_true", help="准备第7课六份真实问数样本")
    parser.add_argument("--route", help="另选网关路由，默认复用已验证过的抽取")
    parser.add_argument("--target", type=int, choices=range(1, len(REFERENCES) + 1), default=len(REFERENCES))
    parser.add_argument("--all-candidates", action="store_true", help="抽取全部已归档候选，供主控全量运行")
    args = parser.parse_args()
    REPORTS.mkdir(parents=True, exist_ok=True)
    with (REPORTS / "prepare.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if args.ids or args.query_sample:
            requests = QUERY_SAMPLE if args.query_sample else [(aid, "buyback") for aid in args.ids]
            prepare_samples([(aid, args.route or route) for aid, route in requests])
        else:
            prepare(args.target, args.route, args.all_candidates)


if __name__ == "__main__":
    main()
