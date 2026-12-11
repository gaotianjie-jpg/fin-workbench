#!/bin/sh
# 宿主机前台入口：本课四个服务各用固定的开发端口；Ctrl-C 只结束本次启动的宿主进程。
set -eu
cd "$(dirname "$0")/.."
export DATABASE_URL=postgresql://fw_app@127.0.0.1:5505/workbench
export ANALYST_DATABASE_URL=postgresql://ro_analyst@127.0.0.1:5505/workbench
export COST_DATABASE_URL=postgresql://fw_app@127.0.0.1:5505/workbench
export PDF_ARCHIVE_DIR=/Volumes/Lexar/fin-workbench-data/pdfs
export SCHEDULING_FAST_DEMO="${SCHEDULING_FAST_DEMO:-1}"
export BACKEND_URL=http://127.0.0.1:8105 NEXT_TELEMETRY_DISABLED=1
export SCHEDULING_LIVE=0
if curl -fsS --max-time 2 "$BACKEND_URL/health" >/dev/null 2>&1 ||
   curl -fsS --max-time 2 http://127.0.0.1:3105/health >/dev/null 2>&1; then
    # 再运行同一命令时核对既有课堂，不抢占端口或改写运行中的网页构建。
    make lesson-10-airflow-enable
    make lesson-check N=10
    echo '原有课堂已就绪　http://127.0.0.1:3105/ledger/scheduling'
    exit 0
fi
MIGRATION_DATABASE_URL=postgresql+psycopg://fw_owner@127.0.0.1:5505/workbench uv run alembic upgrade head
make lesson-10-setup lesson-10-prepare
# 先完成耗时的网页构建，避免占用课堂时间。
(cd web && npm ci --offline --no-audit --no-fund && npm run build)
make lesson-10-airflow-up
pids=""
stop() {
    scripts/lesson10_airflow.sh pause >/dev/null 2>&1 || true
    for pid in $pids; do kill "$pid" 2>/dev/null || true; done
}
trap stop EXIT
trap 'exit 0' HUP INT TERM
scripts/lesson10_airflow.sh backend uv run uvicorn backend.main:app --host 127.0.0.1 --port 8105 &
pids="$!"
(cd web && exec ./node_modules/.bin/next start -H 127.0.0.1 -p 3105) &
pids="$pids $!"
# 开发库重建后告警编号可从头使用，每堂课单独记已送达的编号。
uv run python scripts/notifier.py --backend "$BACKEND_URL" --skip-existing --state-file ':memory:' --interval 2 &
pids="$pids $!"
for _ in 1 2 3 4 5 6 7 8 9 10; do
    if curl -fsS --max-time 2 "$BACKEND_URL/health" >/dev/null 2>&1 &&
       curl -fsS --max-time 4 http://127.0.0.1:3105/health >/dev/null 2>&1; then break; fi
    sleep 1
done
make lesson-10-airflow-enable
make lesson-check N=10
echo '课堂入口 http://127.0.0.1:3105/ledger/scheduling，Ctrl-C 结束本次宿主服务。'
wait
