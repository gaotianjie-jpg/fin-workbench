"""同一批人工表格按页、表、行、列评测。所有网页查询都在会话时点内。"""

import hashlib
import json
import re
from pathlib import Path

from psycopg.types.json import Jsonb

from backend.common import effects

ENGINES = ("pdfplumber", "docling")
NAMES = {"pdfplumber": "pdfplumber", "docling": "Docling"}
# 适配规则也是解析版本的一部分，避免断点重跑把旧格式当作新结果。
VERSIONS = {"pdfplumber": "0.11.11/逐页2", "docling": "2.157.0/逐页1"}
LICENSES = [
    ["pdfplumber", "MIT，分发时保留版权与许可声明。"],
    [
        "Docling",
        "代码 MIT。外盘模型说明列出 Heron 为 Apache-2.0、TableFormer 为 CDLA-Permissive-2.0；RapidOCR 随包模型许可列出 PP-OCR 为 Apache-2.0。分发时按各自许可保留声明。",
    ],
    [
        "MinerU",
        (
            "课程资料 2026-12-08 核至 4.4.0。3.1.0 起使用附加商用条款：使用方及关联方"
            "月活合计超过一亿或月收入超过两千万美元需另获授权。对外提供在线服务须注明使用 MinerU。"
        ),
    ],
]
DEFAULT_GOLD = Path.home() / ".fin-workbench-data/reports/04/tables/gold.json"
GOLD = """
    WITH selected AS (
        SELECT digest,tables_json FROM parser_gold_sets WHERE created_at<=app_as_of()
        ORDER BY created_at DESC,id DESC LIMIT 1
    )
    SELECT s.digest, ref.value AS gold, a.title, a.security_code FROM selected s
    CROSS JOIN LATERAL jsonb_array_elements(s.tables_json) WITH ORDINALITY AS ref(value,ord)
    JOIN raw_announcements a ON a.announcement_id=ref.value->>'announcement_id'
       AND a.sha256=ref.value->>'sha256' AND a.available_at<=app_as_of()
    ORDER BY ref.ord
"""


def load_gold(conn, data):
    tables = data["tables"]
    if not isinstance(tables, list) or not tables:
        raise ValueError("金标需要至少一张人工核对的表")
    seen = set()
    for t in tables:
        key = (t["announcement_id"], t["page"], t["table"])
        if (
            key in seen
            or not isinstance(key[0], str)
            or any(type(n) is not int or n < 1 for n in key[1:])
            or not re.fullmatch(r"[0-9a-f]{64}", t["sha256"])
        ):
            raise ValueError("金标公告、页码、表序号或校验码无效或重复")
        rows = t["rows"]
        if (
            not rows
            or not rows[0]
            or not all(
                isinstance(row, list)
                and len(row) == len(rows[0])
                and all(c is None or isinstance(c, str) for c in row)
                for row in rows
            )
        ):
            raise ValueError("金标必须是矩形行列，可用 null 标明合并覆盖的位置")
        found = conn.execute(
            """
            SELECT 1 FROM raw_announcements WHERE announcement_id=%s AND sha256=%s
                AND available_at<=app_as_of() AND topic='share_buyback'
        """,
            (key[0], t["sha256"]),
        ).fetchone()
        if not found:
            raise ValueError(f"金标公告 {key[0]} 的编号、可用时点或校验码与回购目录不符")
        seen.add(key)
    digest = hashlib.sha256(
        json.dumps(tables, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
    conn.execute(
        """
        INSERT INTO parser_gold_sets(digest,tables_json) VALUES (%s,%s)
        ON CONFLICT(digest) DO NOTHING
    """,
        (digest, Jsonb(tables)),
    )
    return digest


def cell_text(value):
    # 只去掉版面断行和首尾空白，保留数字、小数点、单位和内嵌空格。
    return value.strip().replace("\r", "").replace("\n", "") if isinstance(value, str) else value


def table_for(document, gold):
    for page in document["pages"]:
        if page["page"] == gold["page"]:
            return next(
                (b for b in page["blocks"] if b["type"] == "table" and b["table"] == gold["table"]),
                None,
            )
    return None


def compare(gold, table):
    expected = gold["rows"]
    observed = table["rows"] if table else []
    view = []
    correct = total = extra = 0
    for r in range(max(len(expected), len(observed))):
        wanted = expected[r] if r < len(expected) else []
        got = observed[r] if r < len(observed) else []
        row = []
        for c in range(max(len(wanted), len(got))):
            is_cell = c < len(wanted) and wanted[c] is not None
            has_cell = c < len(got) and got[c] is not None
            expected_text = wanted[c] if is_cell else None
            actual_text = got[c] if has_cell else None
            match = is_cell == has_cell and cell_text(expected_text) == cell_text(actual_text)
            total += is_cell
            correct += is_cell and match
            extra += has_cell and not is_cell
            row.append(
                {
                    "text": actual_text,
                    "expected": expected_text,
                    "match": match,
                    "missing": is_cell and not has_cell,
                }
            )
        view.append(row)
    headers = table["headers"] if table else []
    columns = len(observed[0]) if observed else 0
    header_rows = (
        [headers[i : i + columns] for i in range(0, len(headers), columns)] if columns else []
    )
    return {
        "grid": view,
        "correct": correct,
        "cells": total,
        "extra": extra,
        "unit": table["unit"] if table else "",
        "headers": headers,
        "header_rows": header_rows,
        "continued_from": table.get("continued_from") if table else None,
        "source_pages": table.get("source_pages", []) if table else [],
    }


def choice(conn):
    row = conn.execute("""
        SELECT engine,role_code,created_at FROM parser_choices WHERE created_at<=app_as_of()
        ORDER BY created_at DESC,id DESC LIMIT 1
    """).fetchone()
    return row or {"engine": "pdfplumber", "role_code": None, "created_at": None}


def snapshot(conn, selected=None):
    references = conn.execute(GOLD).fetchall()
    hashes = {r["gold"]["sha256"] for r in references}
    outputs = {}
    active_versions = dict(VERSIONS)
    for engine in ENGINES:
        # 回放旧课时按该时点已入库的适配版本整批比较，不能拿新版本补旧结果。
        if hashes:
            version = conn.execute(
                """
                SELECT version FROM parser_results WHERE app_is_replay() AND engine=%s
                  AND sha256=ANY(%s) AND created_at<=app_as_of()
                ORDER BY created_at DESC,id DESC LIMIT 1
            """,
                (engine, list(hashes)),
            ).fetchone()
            if version:
                active_versions[engine] = version["version"]
        results = conn.execute(
            """
            SELECT sha256, document, elapsed_seconds FROM parser_results
            WHERE sha256=ANY(%s) AND engine=%s AND version=%s AND created_at<=app_as_of()
        """,
            (list(hashes), engine, active_versions[engine]),
        ).fetchall()
        outputs[engine] = {r["sha256"]: r for r in results}
    samples, details = {}, []
    metrics = {}
    for engine in ENGINES:
        results = outputs[engine].values()
        metrics[engine] = {
            "engine": engine,
            "version": active_versions[engine],
            "documents": len(results),
            "required": len(hashes),
            "correct": 0,
            "cells": 0,
            "extra": 0,
            "pages": sum(len(r["document"]["pages"]) for r in results),
            "seconds": sum(r["elapsed_seconds"] for r in results),
        }
    for r in references:
        gold = r["gold"]
        ann = gold["announcement_id"]
        samples[ann] = {
            "announcement_id": ann,
            "title": r["title"],
            "security_code": r["security_code"],
        }
        item = {k: gold.get(k) for k in ("announcement_id", "page", "table", "label", "unit")}
        for engine in ENGINES:
            result = outputs[engine].get(gold["sha256"])
            if result is None:
                item[engine] = None
                continue
            comp = compare(gold, table_for(result["document"], gold))
            for key in ("correct", "cells", "extra"):
                metrics[engine][key] += comp[key]
            item[engine] = comp
        if selected == ann:
            details.append(item)
    for m in metrics.values():
        complete = m["documents"] == m["required"] > 0
        m["accuracy"] = 100 * m["correct"] / m["cells"] if complete and m["cells"] else None
        m["seconds_per_page"] = m["seconds"] / m["pages"] if complete and m["pages"] else None
    return {
        "samples": list(samples.values()),
        "tables": len(references),
        "details": details,
        "metrics": metrics,
        "choice": choice(conn),
        "licenses": LICENSES,
        "gold_version": references[0]["digest"] if references else None,
    }


def record_metrics(conn):
    data = snapshot(conn)
    for name, m in data["metrics"].items():
        for key, label, unit, count in (
            ("accuracy", "表格单元格准确率", "%", "cells"),
            ("seconds_per_page", "每页耗时", "秒/页", "pages"),
        ):
            if m[key] is not None:
                effects.record(
                    "parse",
                    f"{NAMES[name]} {label}",
                    round(m[key], 12),
                    unit=unit,
                    lesson=9,
                    version=m["version"],
                    sample_size=m[count],
                    note=f"表格金标 {data['gold_version']}",
                    conn=conn,
                )
    return data["metrics"]


def export_report(data):
    lines = [
        "# 解析工具选型意见",
        "",
        f"参考答案版本 {data['gold_version'] or '未装载'}",
        f"人工参考答案共 {len(data['samples'])} 份公告、{data['tables']} 个逐页表格。",
        "按同一页同一张表的行列逐格比较。仅忽略版面断行和首尾空白。额外单元格另列。",
        "每页耗时为整份解析时间之和除以总页数，Docling 复用已载入的模型。",
        "",
        "|工具|版本|正确格/参考格|准确率|额外格|总页数|秒/页|",
        "|---|---|---:|---:|---:|---:|---:|",
    ]
    for name, m in data["metrics"].items():
        accuracy = f"{m['accuracy']:.2f}%" if m["accuracy"] is not None else "未测齐"
        speed = f"{m['seconds_per_page']:.3f}" if m["seconds_per_page"] is not None else "未测齐"
        lines.append(
            f"|{NAMES[name]}|{m['version']}|{m['correct']}/{m['cells']}|"
            f"{accuracy}|{m['extra']}|{m['pages']}|{speed}|"
        )
    saved = data["choice"]
    lines += [
        "",
        (
            f"默认解析器为 {NAMES[saved['engine']]}（"
            f"{'已保存选择' if saved['created_at'] else '系统初始值，尚未选择'}）。"
        ),
        "",
        (
            "同批样本上两款工具均测齐后，结合表格错误和每日可用算力选型。"
            "表格列数变化、金额核对失败或整份读不到文字时，请回原件核验。"
        ),
    ]
    default = data["metrics"][saved["engine"]]
    if default["seconds_per_page"] is not None and default["documents"]:
        avg_pages = default["pages"] / default["documents"]
        per_doc = avg_pages * default["seconds_per_page"]
        lines += [
            (
                f"按本批每份平均 {avg_pages:.2f} 页、模型预加载后串行处理估算："
                f"每日 60 至 110 份需 {per_doc:.1f} 至 {per_doc * 110 / 60:.1f} 分钟，"
                f"七万份需 {per_doc * 70000 / 3600:.1f} 小时。"
                "样本特意挑选了表格，回填全库时请用实际总页数复算。"
            )
        ]
    lines += ["", "## 使用许可", ""] + [f"- {name}：{terms}" for name, terms in LICENSES]
    return "\n".join(lines) + "\n"
