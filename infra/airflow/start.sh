#!/bin/sh
set -eu
# 开发容器与宿主后端共用一次性令牌，不写进工作树或日志。
if [ "${SCHEDULING_DEV:-0}" = 1 ]; then
    umask 077
    token=/opt/airflow/internal-token
    if [ ! -s "$token" ]; then
        python -c 'import secrets; print(secrets.token_hex(32))' > "$token"
    fi
    SCHEDULING_INTERNAL_TOKEN="$(cat "$token")"
    export SCHEDULING_INTERNAL_TOKEN
elif [ -n "${SCHEDULING_AIRFLOW_PASSWORD:-}" ]; then
    umask 077
    python -c 'import json,os; print(json.dumps({"operator": os.environ["SCHEDULING_AIRFLOW_PASSWORD"]}))' > "${AIRFLOW__CORE__SIMPLE_AUTH_MANAGER_PASSWORDS_FILE:?缺少登录凭据文件路径}"
    unset SCHEDULING_AIRFLOW_PASSWORD
fi
: "${SCHEDULING_INTERNAL_TOKEN:?后端和调度服务必须配置相同的内部令牌}"
: "${AIRFLOW__DATABASE__SQL_ALCHEMY_CONN:?请配置独立的调度元数据库连接}"
python -m workbench_delivery &
exec airflow standalone
