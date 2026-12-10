# 所有 compose 命令都用 $(COMPOSE)：它固定带上 compose.yaml 和 infra/compose/ 下各工作流的编排文件
# （目录里没有 .yaml 文件时等同于只用 compose.yaml）。DOCKER_COMPOSE 可换成别的 compose 程序。
DOCKER_COMPOSE ?= docker compose
COMPOSE_FILES := compose.yaml $(sort $(wildcard infra/compose/*.yaml))
COMPOSE ?= $(DOCKER_COMPOSE) $(foreach file,$(COMPOSE_FILES),-f $(file))
PYTHON ?= python3
PDF ?= none
PDF_ARCHIVE_DIR ?= /Volumes/Lexar/fin-workbench-data/pdfs
PGDATA_IMAGE ?= /Volumes/Lexar/fin-workbench-data/pgdata.sparseimage
PGDATA_MOUNT ?= /Volumes/fw-pgdata
export START END PDF PDF_ARCHIVE_DIR
.DEFAULT_GOAL := up
.PHONY: up down mount-data safe-stop bootstrap test test-db eval ingest-catalog verify-catalog recompute-available backup restore dev-db lesson-check notifier

# 初始化数据库并启动五个服务。
up: bootstrap

# 停止服务，保留仓库外的数据。
down:
	$(COMPOSE) down

# 挂上外置盘里放数据库的磁盘映像；盘没插就报错，不在本机另建空库。
mount-data:
	@if [ -d "$(PGDATA_MOUNT)/postgres" ] && mount | grep -q " on $(PGDATA_MOUNT) "; then exit 0; fi; \
	if [ ! -f "$(PGDATA_IMAGE)" ]; then echo '请插上 Lexar 外置盘：找不到 $(PGDATA_IMAGE)'; exit 3; fi; \
	diskutil image attach --mountOptions owners "$(PGDATA_IMAGE)" >/dev/null 2>&1 || hdiutil attach -owners on "$(PGDATA_IMAGE)" >/dev/null; \
	mount | grep -q " on $(PGDATA_MOUNT) " || { echo '映像没挂上：$(PGDATA_MOUNT)'; exit 3; }

# 拔外置盘之前运行：先正常关掉全部服务，再卸载放数据库的映像。
safe-stop:
	$(COMPOSE) down
	@if mount | grep -q " on $(PGDATA_MOUNT) "; then hdiutil detach "$(PGDATA_MOUNT)" >/dev/null && echo '数据库映像已卸载，现在可以推出 Lexar。'; fi

# 等数据库就绪后执行迁移，再等待全部服务健康。
bootstrap: mount-data
	$(COMPOSE) up -d --wait postgres
	$(COMPOSE) -f infra/migrate.yaml run --build --rm --no-deps backend alembic upgrade head
	@pdf_flags="$$( $(PYTHON) -m backend.catalog.pdf_volume )" || exit $$?; \
	$(COMPOSE) $$pdf_flags up --build -d --wait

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

# 评测（make eval、make eval-compare 等）在 mk/02-evals.mk。

# 采集指定日期范围的目录，PDF 可选 none、buyback 或 all。
ingest-catalog:
	@test -n "$$START" && test -n "$$END" || { echo '请设置 START=起日 END=止日，格式为 YYYY-MM-DD'; exit 2; }
	@if [ "$$PDF" != none ]; then $(PYTHON) -m backend.catalog.pdf_volume --required >/dev/null || exit $$?; fi
	$(COMPOSE) exec -T backend python -m backend.catalog --start "$$START" --end "$$END" --pdf "$$PDF"

# 核对已入库日期；指定 START 和 END 可逐日检查整个区间，包括库中为空的日期。
verify-catalog:
	@set -- --verify; \
	if [ -n "$$START$$END" ]; then set -- "$$@" --start "$$START" --end "$$END"; fi; \
	$(COMPOSE) exec -T backend python -m backend.catalog "$$@"

# 备份从第 10 课开始。
backup:
	@echo '第 10 课加'; exit 1

# 恢复从第 10 课开始。
restore:
	@echo '第 10 课加'; exit 1

# 起一个开发用的一次性数据库并跑好迁移：make dev-db NAME=07 PORT=5507。
# 再拷一份回购公告目录进来用 scripts/dev_db.sh seed <名字>，用完 scripts/dev_db.sh down <名字>。
dev-db:
	@test -n "$(NAME)" && test -n "$(PORT)" || { echo '请设置 NAME=名字 PORT=端口，例如 make dev-db NAME=07 PORT=5507'; exit 2; }
	scripts/dev_db.sh up "$(NAME)" "$(PORT)"

# 课前检查：make lesson-check N=02 跑 scripts/lesson_check/02.sh，全部就绪才返回 0。
lesson-check:
	@test -n "$(N)" || { echo '请设置 N=课次（两位数），例如 make lesson-check N=02'; exit 2; }
	@if [ -f "scripts/lesson_check/$(N).sh" ]; then sh "scripts/lesson_check/$(N).sh"; else echo '这一课还没有课前检查'; exit 1; fi

# 在宿主机上跑告警通知器：有新的未确认告警就弹 Mac 系统通知。BACKEND 可指到别的后端。
BACKEND ?= http://127.0.0.1:8000
notifier:
	$(PYTHON) scripts/notifier.py --backend "$(BACKEND)"

# 各工作流自己的目标放在 mk/<工作流>.mk，这里统一包含。
-include mk/*.mk
