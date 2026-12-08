COMPOSE ?= docker compose
PYTHON ?= python3
PDF ?= none
export START END PDF
.DEFAULT_GOAL := up
.PHONY: up down bootstrap test test-db eval ingest-catalog recompute-available backup restore

# 初始化数据库并启动五个服务。
up: bootstrap

# 停止服务，保留仓库外的数据。
down:
	$(COMPOSE) down

# 等数据库就绪后执行迁移，再等待全部服务健康。
bootstrap:
	$(COMPOSE) up -d --wait postgres
	$(COMPOSE) -f compose.yaml -f infra/migrate.yaml run --build --rm --no-deps backend alembic upgrade head
	$(COMPOSE) up --build -d --wait

# 用当前解释器运行离线测试，可用 PYTHON 选定环境。
test:
	PYTHONDONTWRITEBYTECODE=1 $(PYTHON) -m pytest -q

# 从本机 .env 载入密码，在已迁移的数据库上运行可回滚的集成测试。
test-db:
	@env -u POSTGRES_PASSWORD uv run --locked --env-file .env sh -c 'export PGPASSWORD="$${POSTGRES_PASSWORD:?缺少 POSTGRES_PASSWORD}"; \
		export WORKBENCH_TEST_DATABASE_URL=postgresql://fw_owner@127.0.0.1:5432/workbench; \
		exec python -m pytest -q tests/test_storage_integration.py'

# 根据原始毫秒值和当前交易日历重算已入库公告的可用时间。
recompute-available:
	$(COMPOSE) exec -T backend python -m backend.catalog.recompute

# 评测从第 3 课开始。
eval:
	@echo '第 3 课加'; exit 1

# 采集指定日期范围的目录，PDF 可选 none、buyback 或 all。
ingest-catalog:
	@test -n "$$START" && test -n "$$END" || { echo '请设置 START=起日 END=止日，格式为 YYYY-MM-DD'; exit 2; }
	$(COMPOSE) exec -T backend python -m backend.catalog --start "$$START" --end "$$END" --pdf "$$PDF"

# 备份从第 10 课开始。
backup:
	@echo '第 10 课加'; exit 1

# 恢复从第 10 课开始。
restore:
	@echo '第 10 课加'; exit 1
