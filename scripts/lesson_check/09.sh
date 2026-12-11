#!/bin/sh
# 和网页使用同一套时点接口，检查课堂需要的真实靶子与数字。
set -eu
export API="${API:-http://127.0.0.1:8000}" WEB="${WEB:-http://127.0.0.1:3000}"
python3 - <<'PY'
import json
import os
import sys
from urllib.request import urlopen

def read(base, path):
    with urlopen(os.environ[base] + path, timeout=20) as r:
        return r.read()

def api(path):
    return json.loads(read("API", path))

def archived():
    years = api("/archive")["years"]
    return sum(y["archived"] for y in years)>0 and all(y["inspected_docs"]==y["archived"] for y in years)

def pairs():
    report = api("/reconciliation?status=different&limit=1")
    if not report.get("run") or not report["items"]:
        return False
    stats = report["stats"]
    return (
        all(stats["counts"][status] > 0 for status in ("matched", "ours_only", "theirs_only", "different"))
        and stats["fields"] > 0 and stats["rate"] is not None
    )

def parsers():
    report = api("/parsing?announcement_id=1219840335")
    parts = {(part["page"], part["table"]): part for part in report["details"]}
    for engine in ("pdfplumber", "docling"):
        metrics = report["metrics"][engine]
        if metrics["accuracy"] is None or metrics["seconds_per_page"] is None:
            return False
        for position in ((4, 2), (5, 1)):
            if not parts.get(position, {}).get(engine):
                return False
    return True

def recorded_metrics():
    expected = {"两个来源对账一致的比例"}
    for engine in ("pdfplumber", "Docling"):
        expected.update((f"{engine} 表格单元格准确率", f"{engine} 每页耗时"))
    recorded = api("/effects?lesson=9&history=1")["items"]
    return expected <= {
        row["metric"] for row in recorded
        if row["metric"] in expected and row["latest"]["value"] is not None
        and (row["latest"]["sample_size"] or 0) > 0
    }

ok=True
for label, check in [
    ("原件盘点齐全", archived),
    ("跨页样本 PDF 可打开",lambda:read("API","/announcements/1219840335/pdf").startswith(b"%PDF")),
    ("四类对账结果齐全，有可比数字",pairs),
    ("两款解析器同批评测完成",parsers),
    ("五项课堂效果数字已登记", recorded_metrics),
    ("归档看板、差异报告、解析页可读",lambda:all(
        word.encode() in read("WEB",url) for word,url in [
            ("随机抽查校验码","/archive"),("只核存在的一致","/reconciliation"),
            ("逐格核验","/parsing?announcement_id=1219840335")])),
    ("第 9 课提示卡",lambda:json.loads(read("WEB","/lesson-cards/09"))["lesson"]=="09"),
    ("两份报告均有内容",lambda: all(b.startswith(b"# ") for b in
        (read("WEB","/api/reconciliation/export"),read("WEB","/api/parsing/report")))),
]:
    try:
        if not check(): raise ValueError("缺数据或页面内容")
        print("就绪",label)
    except Exception as exc:
        print("缺项",label,str(exc));ok=False
sys.exit(0 if ok else 1)
PY
