#!/bin/sh
set -eu
api=${API:-http://127.0.0.1:8103}
web=${WEB:-http://127.0.0.1:3103}
curl -fsS "$web/pit" >/dev/null
curl -fsS "$api/pit/rules" >/dev/null
curl -fsS "$web/lesson-cards/08" >/dev/null
sample=$(curl -fsS "$web/api/pit/cases" | python3 -c 'import sys,json; rows=json.load(sys.stdin)["items"]; print(rows[0]["case_id"] if rows else "")')
[ -n "$sample" ] || { echo "请先运行 make lesson-08-prepare"; exit 1; }
curl -fsS "$api/announcements/$sample/pdf" >/dev/null || { echo "课上原件未就绪，请核对外置盘及 PDF_ARCHIVE_DIR"; exit 1; }
curl -fsS "$api/pit/cases" | python3 -c 'import sys,json; n=len(json.load(sys.stdin)["items"]); print("更正案例",n); sys.exit(0 if n>=3 else "请先运行 make lesson-08-prepare")'
curl -fsS -X POST "$api/pit/score" | python3 -c 'import sys,json; r=json.load(sys.stdin); print("前后两次读数",r); sys.exit(0 if all(x["right"] == x["total"] >= 3 for x in r.values()) else "请核对更正来源和金额")'
curl -fsS -X POST -H 'X-Workbench-As-Of: 2025-06-03' "$api/pit/future" | python3 -c 'import sys,json; r=json.load(sys.stdin); print("埋入、正确入口、无截止、按挂网日期", *(r[k] for k in ("total","visible","unfiltered","by_announcement"))); sys.exit(0 if (r["total"],r["visible"],r["unfiltered"])==(10,0,10) else "请核对未来靶子")'
