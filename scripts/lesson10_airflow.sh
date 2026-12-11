#!/bin/sh
# 只操作本工作流。Compose 不加载工作树或调用目录的 .env。
set -eu
cd "$(dirname "$0")/.."
compose() {
    docker compose --env-file /dev/null --project-directory "$PWD" -p fwdev-05 \
        -f infra/compose/05-airflow.yaml --profile lesson-10 "$@"
}
export SCHEDULING_DEV=1 SCHEDULING_DEFAULT_MODE=archive SCHEDULING_LOCAL_LOGIN=true SCHEDULING_LIVE=0
export SCHEDULING_FAST_DEMO="${SCHEDULING_FAST_DEMO:-0}"
export AIRFLOW_META_URL=postgresql+psycopg2://fw_airflow@host.docker.internal:5505/workbench_airflow
export SCHEDULING_BACKEND_URL=http://host.docker.internal:8105 SCHEDULING_UI_PORT=8205
case "${1:-}" in
    up)
        docker run --rm --name fwdev-05-metadb --pull never -i --entrypoint psql \
            pgvector/pgvector:0.8.7-pg18 -X -q -h host.docker.internal -p 5505 \
            -U fw_owner -d postgres < infra/postgres/02-airflow.sql
        # 切换工作树分支时宿主目录可能被替换，原容器仍挂着旧的空目录。
        if [ -n "$(compose ps -q airflow)" ] &&
           ! compose exec -T airflow test -s /opt/airflow/dags/workbench_daily.py; then
            compose up -d --force-recreate --wait --wait-timeout 240 airflow
        else
            compose up -d --wait --wait-timeout 240 airflow
        fi
        ;;
    backend)
        shift
        SCHEDULING_INTERNAL_TOKEN="$(compose exec -T airflow cat /opt/airflow/internal-token </dev/null)"
        export SCHEDULING_INTERNAL_TOKEN SCHEDULING_AIRFLOW_URL=http://127.0.0.1:8205
        SCHEDULING_FAST_DEMO="$(compose exec -T airflow printenv SCHEDULING_FAST_DEMO </dev/null)"
        export SCHEDULING_LOCAL_LOGIN=true SCHEDULING_FAST_DEMO
        exec "$@"
        ;;
    enable)
        # 健康接口检查实际应用库；状态接口另查工作台到调度器的认证通路。
        # 初次建库时 DAG 解析会晚于进程健康，等状态读通后再放行。
        tries=0
        until curl -fsS -m 5 http://127.0.0.1:8105/health/db >/dev/null 2>&1 &&
            curl -fsS -m 10 http://127.0.0.1:8105/scheduling/status 2>/dev/null |
            python3 -c 'import json,sys; sys.exit(json.load(sys.stdin)["airflow_error"] is not None)' 2>/dev/null
        do
            tries=$((tries+1))
            [ "$tries" -lt 30 ] || { echo '请先启动 8105 后端，确认应用库、调度连接和 DAG 解析已就绪。' >&2; exit 1; }
            sleep 2
        done
        compose exec -T airflow airflow dags unpause workbench_daily
        ;;
    pause) compose exec -T airflow airflow dags pause workbench_daily ;;
    check)
        compose exec -T airflow airflow dags list-import-errors --local
        compose exec -T airflow airflow tasks list workbench_daily
        compose exec -T -e PYTHONPATH=/opt/airflow/plugins:/opt/airflow/dags airflow python - < infra/airflow/check.py
        ;;
    down) compose down ;;
    *) echo '用法：lesson10_airflow.sh up|enable|pause|check|backend 命令...|down' >&2; exit 2 ;;
esac
