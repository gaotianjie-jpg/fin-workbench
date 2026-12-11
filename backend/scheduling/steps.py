"""第 10 课每日七步。档案模式从本库冻结的目录重放，原件通过同一归档读取器核验。"""

import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import sys
from collections import Counter
from datetime import date, datetime, time, timedelta
from itertools import batched
from pathlib import Path
from tempfile import NamedTemporaryFile

from psycopg.rows import tuple_row

from backend.catalog import fetch_pdfs
from backend.catalog.__main__ import CatalogStore
from backend.catalog.pdf_volume import open_pdf_root
from backend.catalog.rules import SHANGHAI
from backend.catalog.source import CatalogSource
from backend.common import alerts, db, effects
from backend.extraction.pages import OriginalUnavailable, open_original

from .schema import StepError

DEFAULT_DAY = date(2026, 11, 16)
STEPS = ("catalog", "pdfs", "parse", "extract", "store", "settle", "reconcile")
COMMANDS = {step: f"fw-schedule-{step}" for step in ("parse", "settle", "reconcile")}
DAY_WHERE = "announced_at >= %s AND announced_at < %s"
COLUMNS = """announcement_id, security_code, security_name, exchange, title, topic, official_url,
             announcement_time_ms, announced_at, available_at, catalog_plate, local_path, sha256"""


def bounds(day):
    midnight = datetime.combine(day, time.min, SHANGHAI)
    return midnight - timedelta(days=1), midnight + timedelta(days=2)


def archive_dir():
    return Path(os.getenv("SCHEDULING_ARCHIVE_DIR", "~/.fin-workbench-data/reports/05/archive")).expanduser()


def available_days():
    """只列成功冻结了真实目录的窗口。"""
    return sorted((p.stem for p in archive_dir().glob("????-??-??.json")), reverse=True)


def _archive(day):
    folder = archive_dir()
    path = folder / f"{day}.json"
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    with db.connect() as conn:
        rows = conn.execute(
            f"SELECT {COLUMNS} FROM raw_announcements WHERE {DAY_WHERE} ORDER BY announcement_id",
            bounds(day),
        ).fetchall()
    if not rows:
        return []
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    # 并发备课只发布一份完整文件；已发布的输入保留，方便隔天复算。
    with NamedTemporaryFile(dir=folder, mode="w", encoding="utf-8") as tmp:
        json.dump(rows, tmp, ensure_ascii=False, default=lambda dt: dt.isoformat())
        tmp.flush()
        try:
            os.link(tmp.name, path)
        except FileExistsError:
            pass
    return json.loads(path.read_text(encoding="utf-8"))


def setup(day=DEFAULT_DAY):
    if day >= datetime.now(SHANGHAI).date():
        raise StepError("请选一个已过去的日期装载课堂样本")
    rows = _archive(day)
    if not rows:
        raise StepError("这三天没有归档目录，请换一个有真实记录的历史日期")
    return {"day": day.isoformat(), "catalog": len(rows),
            "originals": sum(bool(r["sha256"]) for r in rows), "mode": "archive"}


def _catalog(day, mode):
    if mode == "outage":
        # 仅这一次运行的目录输入故障，不改抓取器地址，也不会切断其他任务的连接。
        raise StepError("模拟断网：本次运行的目录来源不可达。恢复后按原日期补跑。")
    if mode == "live":
        start, end = bounds(day)
        subprocess.run([sys.executable, "-m", "backend.catalog", "--start", str(start.date()),
                        "--end", str(end.date() - timedelta(days=1)), "--pdf", "none"], check=True)
        return "三个日期的实源目录已抓取，逐板块结果见采集核对记录"
    rows = _archive(day)
    if not rows:
        return "该三日窗口没有已归档的目录，未验证实源覆盖"
    with db.connect() as conn:
        store = CatalogStore(conn)
        for page in batched(rows, 200):
            store.commit_page([{**row, "sha256": None, "local_path": None} for row in page])
    return f"档案重放：三个日期共 {len(rows)} 条真实目录按公告编号重新登记"


def _check_original(row):
    try:
        with open_original(row) as stream:
            actual = hashlib.file_digest(stream, "sha256").hexdigest()
    except OriginalUnavailable as exc:
        raise StepError(exc.detail) from exc
    if actual != row["sha256"]:
        raise StepError(f"公告 {row['announcement_id']} 原件内容与登记的 SHA-256 不符")


def check_sample(day):
    rows = _archive(day)
    for row in rows:
        if row["sha256"]:
            _check_original(row)
            return {"day": str(day), "catalog": len(rows), "original_verified": True}
    raise StepError("演示窗口没有可逐字节核对的归档原件")


def _pdfs(day, mode):
    if mode == "live":
        with db.connect(autocommit=True) as conn, open_pdf_root() as root_fd:
            conn.row_factory = tuple_row
            done, failed = fetch_pdfs.fetch(conn, CatalogSource(), root_fd, "share_buyback", 10**9,
                                           window=bounds(day))
        if failed:
            raise StepError(f"已归档 {done} 份，仍有 {len(failed)} 份失败；首个编号 {next(iter(failed))}")
        with db.connect() as conn:
            verified = _originals(conn, day)["count"]
        return f"新增回购原件已归档 {done} 份，窗口内共核对 {verified} 份原件 SHA-256"
    rows = [row for row in _archive(day) if row["topic"] == "share_buyback"]
    archived = [row for row in rows if row["sha256"]]
    with db.connect() as conn:
        for row in archived:
            _check_original(row)
        with conn.cursor() as cur:
            cur.executemany(fetch_pdfs.SAVE, [
                (row["local_path"], row["sha256"], row["announcement_id"]) for row in archived
            ])
    return f"档案重放：已逐份校验 {len(archived)} 份，另有 {len(rows) - len(archived)} 份未归档"


def _catalog_counts(day, slot, mode):
    """课前档案对冻结来源核数；实源读采集器本轮逐交易所审计。"""
    start, end = bounds(day)
    with db.connect() as conn:
        if mode == "archive":
            rows = _archive(day)
            reference = Counter((datetime.fromisoformat(r["announced_at"]).astimezone(SHANGHAI).date(),
                                 r["catalog_plate"] or (r["exchange"] or "").lower()) for r in rows)
            counts = conn.execute(f"""
                SELECT (announced_at AT TIME ZONE 'Asia/Shanghai')::date AS day,
                       coalesce(catalog_plate, lower(exchange), '') AS plate, count(*) AS n
                FROM raw_announcements WHERE {DAY_WHERE} GROUP BY 1, 2
            """, (start, end)).fetchall()
            actual = {(r["day"], r["plate"]): r["n"] for r in counts}
            gaps = [(d, p, reference[d, p], actual.get((d, p), 0)) for d, p in sorted(reference.keys() | actual.keys())
                    if reference[d, p] != actual.get((d, p), 0)]
        else:
            audit = conn.execute("""
                SELECT DISTINCT ON (catalog_date, plate) catalog_date, plate, expected_count, actual_count
                FROM catalog_scan_audits WHERE catalog_date >= %s AND catalog_date < %s
                ORDER BY catalog_date, plate, id DESC
            """, (start.date(), end.date())).fetchall()
            if len(audit) != 9:
                raise StepError("三天九组采集审计不全，请先完成抓目录")
            gaps = [(r["catalog_date"], r["plate"], r["expected_count"], r["actual_count"]) for r in audit
                    if r["expected_count"] != r["actual_count"]]
        for d, plate, expected, actual_count in gaps:
            if slot == "08:00":
                alerts.fire("warning", "scheduling", f"{d} {plate} 早班对账仍有差额",
                            detail=f"来源 {expected} 条，库内 {actual_count} 条。请在调度页按 {day} 补跑。",
                            dedup_key=f"lesson10-reconcile-{mode}-{d}-{plate}", conn=conn)
    if mode == "archive" and not rows:
        return "窗口内没有冻结档案可供对账"
    label = "冻结档案" if mode == "archive" else "采集接口"
    return f"{label}与库内逐日逐板块核对，有差额 {len(gaps)} 组"


def run_step(day, step, *, mode="archive", slot="08:00"):
    if mode not in {"archive", "outage", "live"} or step not in STEPS:
        raise StepError("未知的采集模式或步骤")
    if mode == "live" and os.getenv("SCHEDULING_LIVE") != "1":
        raise StepError("当前后端仅开放档案演示，实源采集未启用")
    if step == "catalog":
        return {"status": "success", "message": _catalog(day, mode)}
    if mode == "outage":
        raise StepError("断网演练须先恢复，再重新运行下游步骤")
    if step == "pdfs":
        return {"status": "success", "message": _pdfs(day, mode)}
    if step in ("extract", "store"):
        if mode == "archive":
            return {"status": "skipped", "message": "冻结档案演示跳过模型抽取和事件写入"}
        from . import extract

        return {"status": "success", **extract.process(*bounds(day), store=step == "store")}
    check = _catalog_counts(day, slot, mode) + "。" if step == "reconcile" else ""
    program = shutil.which(COMMANDS[step])
    if not program:
        return {"status": "skipped", "message": f"{check}待接命令 {COMMANDS[step]} 未安装，跳过"}
    start, end = bounds(day)
    subprocess.run([program, "--day", str(day), "--start", str(start.date()),
                    "--end", str(end.date() - timedelta(days=1)), "--mode", mode, "--slot", slot], check=True)
    return {"status": "success", "message": f"{check}{COMMANDS[step]} 已完成"}


def _originals(conn, day):
    rows = conn.execute(f"""
        SELECT announcement_id, announcement_time_ms, local_path, sha256 FROM raw_announcements
        WHERE {DAY_WHERE} AND topic='share_buyback' AND sha256 IS NOT NULL ORDER BY announcement_id
    """, bounds(day)).fetchall()
    digest = hashlib.sha256()
    for row in rows:
        _check_original(row)
        digest.update(json.dumps([row["announcement_id"], row["sha256"]]).encode() + b"\n")
    return {"count": len(rows), "sha256": digest.hexdigest()}


def snapshot(day):
    with db.connect() as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        conn.execute("SET LOCAL timezone = 'UTC'")
        pending = conn.execute(f"""
            SELECT count(*) AS count, encode(sha256(convert_to(coalesce(string_agg(
                encode(sha256(convert_to(to_jsonb(p)::text, 'UTF8')), 'hex'), '' ORDER BY p.announcement_id
            ), ''), 'UTF8')), 'hex') AS sha256
            FROM pending_security_codes p JOIN raw_announcements a USING(announcement_id)
            WHERE {DAY_WHERE}
        """, bounds(day)).fetchone()
        r = conn.execute(f"""
            SELECT count(*) AS count, encode(sha256(convert_to(coalesce(string_agg(
                encode(sha256(convert_to(to_jsonb(a)::text, 'UTF8')), 'hex'), '' ORDER BY announcement_id
            ), ''), 'UTF8')), 'hex') AS sha256 FROM raw_announcements a WHERE {DAY_WHERE}
        """, bounds(day)).fetchone()
        e = conn.execute("SELECT n AS count, digest AS sha256 FROM scheduling_event_digest(%s,%s)",
                         bounds(day)).fetchone()
        extra = conn.execute("SELECT * FROM scheduling_extra_digests(%s,%s)", bounds(day)).fetchall()
        names = {"kb_document_chunks": "解析切片", "prediction_settlements": "到期结算"}
        return {"公告目录": r, "已归档回购原件": _originals(conn, day), "回购事件": e, "代码待核实": pending,
                **{names[x["name"]]: {"count": x["n"], "sha256": x["digest"]} for x in extra}}


def _check_runs(day, mode, passes, snapshots):
    first, second = snapshots
    tables = [{"name": k, "first": a, "second": second[k], "matched": a == second[k],
               "included": bool(a["count"] or second[k]["count"])} for k, a in first.items()]
    compared = sum(t["included"] for t in tables)
    matched = sum(t["included"] and t["matched"] for t in tables)
    if not first["公告目录"]["count"] and not second["公告目录"]["count"]:
        raise StepError("窗口内无真实公告，无法计算重复运行效果")
    ratio = 100 * matched / compared
    effects.record("scheduling", "两遍结果一致的比例", ratio, unit="%", version=mode,
                   lesson=10, sample_size=compared,
                   note=f"{day}，{matched}/{compared} 个非空业务组行数和 SHA-256 均一致；逐次运行审计不计入")
    return {"day": str(day), "mode": mode, "ratio": ratio, "matched": matched, "compared": compared,
            "tables": tables, "passes": passes}


def idempotency(day, *, mode="archive", slot="08:00"):
    if day >= datetime.now(SHANGHAI).date():
        raise StepError("请选已过去的日期，避免来源仍在更新")
    if mode not in {"live", "archive"}:
        raise StepError("两遍核对只接受正常来源或冻结档案")
    passes, snapshots = [], []
    for _ in range(2):
        passes.append([{"step": step, **run_step(day, step, mode=mode, slot=slot)} for step in STEPS])
        snapshots.append(snapshot(day))
    return _check_runs(day, mode, passes, snapshots)


def prepare(day=DEFAULT_DAY):
    """课前批处理。每步成功后写断点，故障后从该步重新开始。"""
    setup(day)
    state = archive_dir() / f"{day}.prepare"
    with state.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if state.exists():
            progress = json.loads(state.read_text(encoding="utf-8"))
        else:
            progress = {"passes": [[], []], "snapshots": []}

        def save():
            with NamedTemporaryFile(dir=state.parent, mode="w", encoding="utf-8", delete=False) as tmp:
                json.dump(progress, tmp, ensure_ascii=False)
            os.replace(tmp.name, state)

        for index, results in enumerate(progress["passes"]):
            for step in STEPS[len(results):]:
                results.append({"step": step, **run_step(day, step, slot="08:00")})
                save()
            if len(progress["snapshots"]) == index:
                progress["snapshots"].append(snapshot(day))
                save()
        result = _check_runs(day, "archive", progress["passes"], progress["snapshots"])
        state.unlink()
        return result
