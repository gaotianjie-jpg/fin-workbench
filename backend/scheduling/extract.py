"""实源班次按公告的上海日期续跑批抽取，并核对事件入库回执。"""

import json
import os
from collections import defaultdict

from backend.common import db
from backend.evals import runner
from backend.extraction import dictionary
from backend.extraction.service import default_route

from .schema import StepError


def process(start, end, *, store):
    version = os.getenv("SCHEDULING_PROMPT_VERSION", "v1")
    route = default_route()
    with db.connect() as conn:
        dict_version = dictionary.for_prompt(version, conn=conn).version
        candidates = conn.execute("""
            SELECT (announced_at AT TIME ZONE 'Asia/Shanghai')::date AS day, announcement_id
            FROM raw_announcements WHERE announced_at >= %s AND announced_at < %s
            AND topic = 'share_buyback' AND sha256 IS NOT NULL AND NOT code_needs_review
            ORDER BY day, announcement_id
        """, (start, end)).fetchall()
    group = "scheduling:" + json.dumps([version, route, dict_version], ensure_ascii=False)
    days = defaultdict(list)
    for row in candidates:
        days[row["day"]].append(row["announcement_id"])
    runs = []
    for day, ids in days.items():
        spec = runner.RunSpec(sample_set=str(day), ids=ids, prompt_version=version, route=route,
                              dict_version=dict_version, kind="scheduling", group_id=group,
                              label=str(day), save=True, purpose="extract")
        runs.append(_daily(spec, store))
    if store:
        count = sum(row["stored"] for row in runs)
        message = f"按公告、提示词和实际模型核对：{count} 份已有入库事件，{len(candidates) - count} 份核对未过"
    else:
        message = f"批量抽取完成：窗口内 {len(candidates)} 份，字段核对通过 {sum(r['verified'] for r in runs)} 份"
    return {"message": message, "runs": runs}


def _daily(spec, store):
    # 早晚班、相邻业务日、手工补跑的窗口会重叠。每个披露日和配置只建一批，
    # 持锁到执行结束，另一班可以在同一批里补进迟到的公告。
    with db.connect(autocommit=True) as conn:
        key = spec.group_id + ":" + spec.label
        conn.execute("SELECT pg_advisory_lock(hashtextextended(%s, 10))", (key,))
        run_id = runner.find_run(spec.group_id, spec.label)
        if store:
            if run_id is None:
                raise StepError(f"{spec.label} 尚无抽取批次，请补跑该业务日")
            row = conn.execute("""
                SELECT count(*) FILTER (WHERE i.status = 'ok' AND NOT i.verified) AS rejected,
                       count(e.id) AS stored,
                       count(e.id) FILTER (WHERE coalesce(d.dictionary_version, 'v0') <> %s)
                           AS other_dictionary,
                       count(e.id) FILTER (WHERE coalesce(d.dictionary_version, 'v0') = %s
                           AND jsonb_populate_record(e, i.fields) IS DISTINCT FROM e) AS other_fields
                FROM eval_run_items i
                LEFT JOIN LATERAL fn_buyback_event_stored(i.announcement_id, %s, i.model) e
                  ON i.status = 'ok' AND i.verified
                LEFT JOIN buyback_event_dictionary d ON d.event_id = e.id
                WHERE i.run_id = %s AND i.announcement_id = ANY(%s)
            """, (spec.dict_version, spec.dict_version, spec.prompt_version, run_id, spec.ids)).fetchone()
            if row["other_dictionary"] or row["other_fields"]:
                raise StepError(f"批次 {run_id} 与已入库事件不一致：字典版本不同 {row['other_dictionary']} 份，"
                                f"同一字典的字段值不同 {row['other_fields']} 份。原事件已保留，请查看批次明细")
            if row["rejected"] + row["stored"] != len(spec.ids):
                raise StepError(f"抽取批次 {run_id} 的入库回执不全，请补跑该业务日")
            return {"run_id": run_id, "stored": row["stored"], "rejected": row["rejected"]}
        with conn.transaction():
            if run_id is None:
                run_id = runner.create_run(spec, conn=conn)
            else:
                runner.add_items(run_id, spec.ids, conn=conn)
                # 公共运行器续跑 pending 和 failed；原件恢复或网关补回模型名后也应重试。
                conn.execute("""
                    UPDATE eval_run_items SET status='pending' WHERE run_id=%s
                    AND (status='unavailable' OR (status='ok' AND verified AND model IS NULL))
                """, (run_id,))
        result = runner.execute(run_id)
        if result["status"] != "finished" or result["total"] != result["ok"]:
            raise StepError(f"批次 {run_id} 尚未完成：成功 {result['ok']}/{result['total']} 份，请查看批次明细")
        missing = conn.execute("""
            SELECT count(*) AS n FROM eval_run_items WHERE run_id=%s AND verified AND model IS NULL
        """, (run_id,)).fetchone()["n"]
        if missing:
            raise StepError(f"批次 {run_id} 有 {missing} 份缺少实际模型，无法入库")
        return {"run_id": run_id, "total": result["total"], "verified": result["verified"]}
