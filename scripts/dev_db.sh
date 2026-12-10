#!/bin/sh
# 开发用的一次性数据库：和正式库隔开，数据放内存，删掉容器就没了。
#   scripts/dev_db.sh up <名字> <端口>     起库、建角色、跑迁移
#   scripts/dev_db.sh seed <名字>          从正式库只读拷一份回购公告目录进来
#   scripts/dev_db.sh down <名字>          删掉
set -eu
cmd="${1:?用法见文件头}"; name="fwdev-${2:?缺名字}"
repo="$(cd "$(dirname "$0")/.." && pwd)"
case "$cmd" in
up)
    port="${3:?缺端口}"
    docker rm -f "$name" >/dev/null 2>&1 || true
    docker run -d --name "$name" -p "127.0.0.1:$port:5432" --tmpfs /var/lib/postgresql \
        -e POSTGRES_DB=workbench -e POSTGRES_USER=fw_owner -e POSTGRES_HOST_AUTH_METHOD=trust \
        -e TZ=Asia/Shanghai pgvector/pgvector:0.8.7-pg18 >/dev/null
    until docker exec "$name" pg_isready -h 127.0.0.1 -U fw_owner -d workbench >/dev/null 2>&1; do sleep 1; done
    pw="$(openssl rand -hex 16)"
    docker exec -i -e APP_DB_PASSWORD="$pw" -e ANALYST_DB_PASSWORD="$pw" \
        -e LITELLM_DB_PASSWORD="$pw" -e PHOENIX_DB_PASSWORD="$pw" "$name" \
        psql -X -q -h 127.0.0.1 -U fw_owner -d workbench < "$repo/infra/postgres/01-databases.sql" >/dev/null
    # 和正式启动、CI 一样只认一个头。多个头在这里就要暴露出来，不能等合并时才发现。
    export MIGRATION_DATABASE_URL="postgresql+psycopg://fw_owner@127.0.0.1:$port/workbench"
    if [ "$(cd "$repo" && uv run alembic heads 2>/dev/null | grep -c '(head)')" -gt 1 ]; then
        echo "迁移有多个头，先把 down_revision 接成一条链：" >&2
        (cd "$repo" && uv run alembic heads) >&2
        exit 1
    fi
    (cd "$repo" && uv run alembic upgrade head >/dev/null) || { echo "迁移失败，见上面的报错。" >&2; exit 1; }
    echo "WORKBENCH_TEST_DATABASE_URL=postgresql://fw_owner@127.0.0.1:$port/workbench"
    echo "DATABASE_URL=postgresql://fw_app@127.0.0.1:$port/workbench"
    echo "ANALYST_DATABASE_URL=postgresql://ro_analyst@127.0.0.1:$port/workbench"
    ;;
seed)
    main="${FW_MAIN_REPO:-/Users/tianjie/Desktop/fin-workbench}"
    cols="$(docker exec "$name" psql -X -At -h 127.0.0.1 -U fw_owner -d workbench -c \
        "select string_agg(quote_ident(column_name), ',' order by ordinal_position) from information_schema.columns where table_name='raw_announcements' and is_generated='NEVER'")"
    (cd "$main" && docker compose exec -T postgres psql -X -U fw_owner -d workbench -c \
        "COPY (SELECT $cols FROM raw_announcements WHERE topic='share_buyback') TO STDOUT") |
        docker exec -i "$name" psql -X -q -h 127.0.0.1 -U fw_owner -d workbench -c \
        "CREATE TEMP TABLE s AS SELECT $cols FROM raw_announcements WITH NO DATA; COPY s($cols) FROM STDIN; INSERT INTO raw_announcements($cols) SELECT $cols FROM s ON CONFLICT (announcement_id) DO UPDATE SET local_path=EXCLUDED.local_path, sha256=EXCLUDED.sha256"
    docker exec "$name" psql -X -At -h 127.0.0.1 -U fw_owner -d workbench -c \
        "select '回购公告 '||count(*)||' 条，其中已有原件 '||count(sha256)||' 份' from raw_announcements"
    ;;
down) docker rm -f "$name" >/dev/null && echo "已删除 $name" ;;
*) echo "未知命令 $cmd"; exit 2 ;;
esac
