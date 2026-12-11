"""金标：预填、埋错例、逐格核定、核完统计。

流程：抽好 20 份 → 用参考版提示词预填（prefill）→ 在预填里故意改错几处（plant_traps，位置只记在
eval_gold_traps，核完之前任何接口都不往外给）→ 学员逐格"确认"或"改正"（review，只增）→
核完看找出了几个（summary）。每格的答案是最新一次核定：确认取预填值，改正取改后的值。
"""

import itertools
import random
import re
from datetime import timedelta

from psycopg.types.json import Jsonb

from backend import extraction
from backend.buyback import AMOUNT, FIELDS, MONEY_FIELDS
from backend.common import db, effects
from backend.extraction import OriginalUnavailable
from backend.extraction import dictionary as dictionaries

from . import runner, samples
from .normalize import FIELD_LABELS, SEPARATOR, Invalid, normalize
from .util import connection, squeeze

CELL_KEYS = ("value", "page", "quote")
TRAP_LABELS = {
    "magnitude_zero": "金额差一个零", "magnitude_unit": "金额单位改错", "bounds_swapped": "上下限填反",
    "stage_wrong": "阶段选错", "zero_for_missing": "把没写的填成 0", "quote_mismatch": "原句对不上",
}
# 埋的顺序：先保证每种各有一处，再补到要的数量。
TRAP_PLAN = ("magnitude_zero", "bounds_swapped", "stage_wrong", "zero_for_missing", "quote_mismatch",
             "magnitude_unit", "zero_for_missing", "stage_wrong", "magnitude_zero", "quote_mismatch")
OTHER_STAGE = {"进展": "实施结果", "首次回购": "进展", "实施结果": "进展", "完成": "终止", "终止": "完成",
               "方案": "回购报告书", "预案": "回购报告书", "回购报告书": "方案", "期限届满": "进展"}
PAUSE = timedelta(minutes=5)  # 两次核定隔得比这久，算中间离开了，不计入用时


class GoldError(Exception):
    """核定时的输入不对，或者现在不能做这一步。status_code 是建议回给网页的 HTTP 状态。"""

    def __init__(self, status_code, detail):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


POSITION_KEYS = ("quote_start", "quote_end", "value_start", "value_end")


def strip_cell(cell, *, positions=False):
    """只留值、页码、原句三样；空格子返回 None。

    positions=True 时带上原句和值在页文字里的确切位置（原件阅读器靠它精确标黄）。
    金标预填一律不带：埋了错的格位置对不上，带了反而一眼看出哪格被动过。
    """
    if not isinstance(cell, dict) or cell.get("value") in (None, ""):
        return None
    value, quote, page = cell.get("value"), cell.get("quote"), cell.get("page")
    if isinstance(value, list):  # 多选的选项字段
        value = SEPARATOR.join(str(item) for item in value)
    kept = {"value": value if isinstance(value, str) else str(value),
            "page": page if type(page) is int else None,
            "quote": quote if isinstance(quote, str) else None}
    if positions and all(type(cell.get(key)) is int for key in POSITION_KEYS):
        kept.update({key: cell[key] for key in POSITION_KEYS})
    return kept


def strip_cells(evidence, *, positions=False):
    return {name: strip_cell((evidence or {}).get(name), positions=positions) for name in FIELDS}


def prefill(*, route="buyback", prompt_version="ref", dict_version="", concurrency=4, progress=None):
    """用参考版提示词把金标逐份抽一遍，存成预填答案。抽过的不重抽；失败的份再调一次就续上。

    dict_version 是字段字典版本：不给就用这版提示词配的那一版。金标要和学员以后被测的提示词用同一版字典，
    否则选项对不上，分数没有意义。
    """
    summary = runner.run(runner.RunSpec(
        sample_set=samples.GOLD, prompt_version=prompt_version, route=route, kind="gold_prefill",
        dict_version=dict_version, group_id="gold-prefill", label=f"{prompt_version}/{route}",
        concurrency=concurrency,
    ), progress=progress)
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT announcement_id, evidence FROM eval_run_items WHERE run_id = %s AND status = 'ok'",
            (summary["run_id"],)).fetchall()
        for row in rows:
            conn.execute("""
                INSERT INTO eval_gold_prefill (announcement_id, run_id, fields) VALUES (%s, %s, %s)
                ON CONFLICT (announcement_id) DO NOTHING
            """, (row["announcement_id"], summary["run_id"], Jsonb(strip_cells(row["evidence"]))))
        filled = conn.execute("SELECT count(*) AS n FROM eval_gold_prefill").fetchone()["n"]
    return {**summary, "prefilled": filled}


def _shift_zero(value):
    """把金额的数字少写一个零（没有零可去就多写一个），单位不动。"""
    match = AMOUNT.fullmatch(value.strip().replace("，", ","))
    if not match:
        return None
    number, fraction, unit = match.groups()
    digits = number.replace(",", "")
    digits = digits[:-1] if digits.endswith("0") and len(digits) > 1 else digits + "0"
    if "," in number:
        digits = f"{int(digits):,}"
    gap = re.search(r"\s*(?=(亿元|万元|元)$)", value.strip())
    return f"{digits}{fraction or ''}{gap.group(0) if gap else ''}{unit}"


def _swap_unit(value):
    for old, new in (("万元", "亿元"), ("亿元", "万元")):
        if value.strip().endswith(old):
            return value.strip()[: -len(old)] + new
    return None


def other_stage(current, options=None):
    """换一个不一样的阶段。字典给了选项就从选项里挑（埋进去的也得是合法选项，才看不出破绽）。"""
    current = "".join(str(current).split())
    if options:
        others = [option for option in options if option != current]
        if others:
            at = options.index(current) if current in options else 0
            return others[at % len(others)]
    return OTHER_STAGE.get(current, "进展")


def make_trap(kind, fields, stage_options=None):
    """在一份的预填里埋一种错。返回 {字段: 改后的格子}；这份埋不了这种错返回 None。"""
    filled = {name: cell for name, cell in fields.items() if cell}
    money = [name for name in MONEY_FIELDS if name in filled and name != "price_cap"]
    if kind in ("magnitude_zero", "magnitude_unit"):
        change = _shift_zero if kind == "magnitude_zero" else _swap_unit
        for name in money:
            value = change(filled[name]["value"])
            if value and value != filled[name]["value"]:
                return {name: {**filled[name], "value": value}}
    if kind == "bounds_swapped":
        lower, upper = filled.get("amount_lower"), filled.get("amount_upper")
        if lower and upper and lower["value"] != upper["value"]:
            return {"amount_lower": upper, "amount_upper": lower}
    if kind == "stage_wrong" and "stage" in filled:
        return {"stage": {**filled["stage"], "value": other_stage(filled["stage"]["value"], stage_options)}}
    if kind == "zero_for_missing" and filled:
        donor = filled.get("amount_upper") or filled.get("stage") or next(iter(filled.values()))
        for name in ("amount_lower", "repurchased_amount", "amount_upper"):
            if fields.get(name) is None:
                return {name: {"value": "0元", "page": donor["page"], "quote": donor["quote"]}}
    if kind == "quote_mismatch":
        for name in ("price_cap", "funding_source", "purpose", "first_plan_date"):
            for other, donor in filled.items():
                if name in filled and other != name and donor["quote"] != filled[name]["quote"] \
                        and filled[name]["value"] not in (donor["quote"] or ""):
                    return {name: {**filled[name], "page": donor["page"], "quote": donor["quote"]}}
    return None


def plant_traps(*, seed=samples.DEFAULT_SEED, count=8, conn=None):
    """在预填答案里埋错例，一份最多埋一种。已经埋过就不再埋；已经开始核定了也不许再埋。"""
    with connection(conn) as c:
        existing = c.execute("SELECT count(*) AS n FROM eval_gold_traps").fetchone()["n"]
        if existing:
            return {"planted": existing, "created": False}
        if c.execute("SELECT 1 FROM eval_gold_reviews LIMIT 1").fetchone():
            raise GoldError(409, "金标已经开始核定，不能再埋错例")
        docs = c.execute(
            "SELECT announcement_id, fields FROM eval_gold_prefill ORDER BY announcement_id").fetchall()
        stage_options = _stage_options(c)
        random.Random(seed).shuffle(docs)
        used, planted = set(), 0
        for kind in TRAP_PLAN[:count]:
            for doc in docs:
                if doc["announcement_id"] in used:
                    continue
                changes = make_trap(kind, doc["fields"], stage_options)
                if not changes:
                    continue
                used.add(doc["announcement_id"])
                for name, cell in changes.items():
                    c.execute("""
                        INSERT INTO eval_gold_traps (announcement_id, field, trap_type, planted, truth)
                        VALUES (%s, %s, %s, %s, %s)
                    """, (doc["announcement_id"], name, kind, Jsonb(cell), Jsonb(doc["fields"].get(name))))
                    planted += 1
                c.execute("UPDATE eval_gold_prefill SET fields = %s WHERE announcement_id = %s",
                          (Jsonb({**doc["fields"], **changes}), doc["announcement_id"]))
                break
        return {"planted": planted, "created": True}


def _stage_options(conn):
    """预填用的那版字段字典里，阶段有哪些选项；阶段是抄原文的（没有选项）返回 None。"""
    run = conn.execute("""
        SELECT r.prompt_version, r.dict_version FROM eval_gold_prefill p JOIN eval_runs r ON r.id = p.run_id
        ORDER BY r.id DESC LIMIT 1
    """).fetchone()
    if run is None:
        return None
    try:
        found = dictionaries.get(run["dict_version"], conn=conn) if run["dict_version"] \
            else dictionaries.for_prompt(run["prompt_version"], conn=conn)
    except dictionaries.DictionaryUnavailable:
        return None
    return (found.choices().get("stage") or {}).get("options")


DOCS = """
    SELECT i.announcement_id, i.stratum, i.ordinal, a.title, a.security_code, a.security_name,
           a.announced_at, p.fields IS NOT NULL AS prefilled,
           (SELECT count(DISTINCT field) FROM eval_gold_reviews r
            WHERE r.announcement_id = i.announcement_id) AS reviewed,
           (SELECT count(*) FROM eval_gold_answers g
            WHERE g.announcement_id = i.announcement_id AND g.action = 'correct') AS corrected
    FROM eval_set_items i JOIN raw_announcements a USING (announcement_id)
    LEFT JOIN eval_gold_prefill p USING (announcement_id)
    WHERE i.set_name = 'gold' ORDER BY i.ordinal
"""


def summary(conn=None):
    """核定进度；全部核完之后才给出埋的错例找出几个、漏了哪几个。"""
    with connection(conn) as c:
        docs = c.execute(DOCS).fetchall()
        times = [row["created_at"] for row in c.execute(
            "SELECT created_at FROM eval_gold_reviews ORDER BY id")]
        traps_ready = c.execute("SELECT EXISTS (SELECT 1 FROM eval_gold_traps) AS ready").fetchone()["ready"]
        total_cells = len(docs) * len(FIELDS)
        reviewed = sum(doc["reviewed"] for doc in docs)
        complete = bool(docs) and reviewed == total_cells
        traps = None
        if complete:
            rows = c.execute("""
                SELECT t.announcement_id, t.field, t.trap_type, t.planted, t.truth, g.action, g.cell
                FROM eval_gold_traps t LEFT JOIN eval_gold_answers g USING (announcement_id, field)
                ORDER BY t.id
            """).fetchall()
            items = [{**row, "field_label": FIELD_LABELS[row["field"]],
                      "trap_label": TRAP_LABELS.get(row["trap_type"], row["trap_type"]),
                      "found": row["action"] == "correct"} for row in rows]
            traps = {"planted": len(items), "found": sum(item["found"] for item in items),
                     "items": items}
    spent = sum((later - earlier for earlier, later in itertools.pairwise(times)
                 if later - earlier <= PAUSE), timedelta())
    return {
        "docs": docs, "total_docs": len(docs), "total_cells": total_cells, "reviewed_cells": reviewed,
        "complete": complete, "corrected_cells": sum(doc["corrected"] for doc in docs),
        "minutes": round(spent.total_seconds() / 60, 1) if times else None,
        "started_at": times[0] if times else None, "last_at": times[-1] if times else None,
        "traps": traps, "traps_ready": traps_ready,  # 只说埋没埋，不说埋在哪
    }


def finish(conn=None):
    """核完之后登记这一课的效果数字：埋的错例找出几个、找出的比例、核定用时。"""
    result = summary(conn)
    if not result["complete"]:
        raise GoldError(409, f"还没核完：{result['reviewed_cells']} / {result['total_cells']} 格")
    traps = result["traps"]
    common = {"lesson": 3, "version": "金标 v1", "conn": conn}
    effects.record("extract", "埋的错例找出个数", traps["found"], unit="个", sample_size=traps["planted"],
                   **common)
    if traps["planted"]:
        effects.record("extract", "埋的错例找出比例", round(100 * traps["found"] / traps["planted"], 1),
                       unit="%", sample_size=traps["planted"], **common)
    effects.record("extract", "金标改动格数", result["corrected_cells"], unit="格",
                   sample_size=result["total_cells"], **common)
    if result["minutes"] is not None:
        effects.record("extract", "金标核定用时", result["minutes"], unit="分钟",
                       sample_size=result["total_docs"], **common)
    return result


def doc(announcement_id, conn=None):
    """一份金标的预填答案和每格最新的核定。不含埋错信息。"""
    with connection(conn) as c:
        row = c.execute("""
            SELECT i.announcement_id, i.stratum, i.ordinal, a.title, a.security_code, a.security_name,
                   a.announced_at, p.fields
            FROM eval_set_items i JOIN raw_announcements a USING (announcement_id)
            LEFT JOIN eval_gold_prefill p USING (announcement_id)
            WHERE i.set_name = 'gold' AND i.announcement_id = %s
        """, (announcement_id,)).fetchone()
        if row is None:
            raise GoldError(404, "这份公告不在金标里")
        if row["fields"] is None:
            raise GoldError(409, "这份金标还没有预填答案，请主控先跑 make lesson-03-prepare")
        reviews = {r["field"]: r for r in c.execute("""
            SELECT field, action, cell, note, role_code, reviewed_at FROM eval_gold_answers
            WHERE announcement_id = %s
        """, (announcement_id,))}
        neighbours = [r["announcement_id"] for r in c.execute(
            "SELECT announcement_id FROM eval_set_items WHERE set_name = 'gold' ORDER BY ordinal")]
    at = neighbours.index(announcement_id)
    cells = [{"field": name, "label": FIELD_LABELS[name], "prefill": row["fields"].get(name),
              "review": reviews.get(name)} for name in FIELDS]
    return {**{key: row[key] for key in row if key != "fields"}, "cells": cells,
            "position": at + 1, "total": len(neighbours),
            "previous": neighbours[at - 1] if at else None,
            "next": neighbours[at + 1] if at + 1 < len(neighbours) else None}


def locate(announcement_id, text, limit=20):
    """在原件里找一段文字出现在哪几页的哪一行（不管空格和换行），给改正时指认原句用。"""
    wanted = squeeze(text)
    if not wanted:
        return []
    pages = extraction.announcement_pages(announcement_id)
    found = []
    for number, page in enumerate(pages, 1):
        lines = [line for line in page.split("\n") if line.strip()]
        hits = [line.strip() for line in lines if wanted in squeeze(line)]
        if not hits and wanted in squeeze(page):
            # 跨行了：把相邻两行拼起来找。
            hits = [f"{a.strip()}\n{b.strip()}" for a, b in itertools.pairwise(lines)
                    if wanted in squeeze(a + b)]
        found += [{"page": number, "quote": hit} for hit in hits]
        if len(found) >= limit:
            break
    return found[:limit]


def check_cell(field, value, page, quote, announcement_id):
    """改正时填的值要能换算；原句和页码尽量核对，核不了（盘没插）不拦。返回原句找没找到。"""
    if field not in FIELDS:
        raise GoldError(422, "没有这个字段")
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise GoldError(422, "改正的值不能是空白；原文没写就选“应为空”")
    if isinstance(normalize(field, {"value": value}), Invalid):
        hint = "金额要带单位，写成 6,000万元、1.2亿元、25,431,200.00元 这样" if field in MONEY_FIELDS \
            else "日期写成 2024年10月8日 或 2024-10-08"
        raise GoldError(422, f"这个值换算不了：{hint}")
    if not quote or not page:
        raise GoldError(422, "请指认原句：给出页码和那一句原文")
    try:
        pages = extraction.announcement_pages(announcement_id)
    except OriginalUnavailable:
        return None
    return 1 <= page <= len(pages) and squeeze(quote) in squeeze(pages[page - 1])


def review(announcement_id, field, action, *, value=None, page=None, quote=None, note=None,
           role="research", conn=None):
    """记一次核定：confirm 确认预填值；correct 改正（value 为 None 表示这一格应为空）。"""
    if action not in ("confirm", "correct"):
        raise GoldError(422, "action 只能是 confirm 或 correct")
    quote_found = None
    if action == "correct":
        quote_found = check_cell(field, value, page, quote, announcement_id)
    elif field not in FIELDS:
        raise GoldError(422, "没有这个字段")
    with connection(conn) as c:
        if not c.execute("SELECT 1 FROM eval_gold_prefill WHERE announcement_id = %s",
                         (announcement_id,)).fetchone():
            raise GoldError(404, "这份公告不在金标里，或者还没有预填答案")
        if action == "confirm":
            value = page = quote = None
        elif value is None:
            page = quote = None
        row = c.execute("""
            INSERT INTO eval_gold_reviews (announcement_id, field, action, value, page, quote, note, role_code)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id, announcement_id, field, action, value, page, quote, note, created_at
        """, (announcement_id, field, action, value, page, quote, note or None, role)).fetchone()
    return {**row, "quote_found": quote_found}


def answers(conn=None, *, complete_only=True):
    """金标答案：{公告编号: {字段: 格子或 None}}。缺省只给八格都核过的份。"""
    with connection(conn) as c:
        rows = c.execute("SELECT announcement_id, field, cell FROM eval_gold_answers").fetchall()
    result = {}
    for row in rows:
        result.setdefault(row["announcement_id"], {})[row["field"]] = strip_cell(row["cell"])
    if complete_only:
        result = {key: cells for key, cells in result.items() if len(cells) == len(FIELDS)}
    return result
