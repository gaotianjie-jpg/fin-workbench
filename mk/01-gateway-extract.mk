# 工作流 01：第 1 课（网关、调用实验、成本测算）和第 2 课（字段字典、提示词、抽查）。

.PHONY: lesson-01-prepare lesson-01-setup dev-gateway

# 第 1 课没有要提前跑的大批处理。这一条真调一次模型，确认从后端到网关到百炼整条路是通的：
# 随机挑一份有原件的回购公告，用参考版提示词抽 1 次，报 token、首字延迟、耗时和费用（约 0.003 美元）。
#   make lesson-01-prepare [API=http://127.0.0.1:8101]
API ?= http://127.0.0.1:8000
lesson-01-prepare:
	@$(PYTHON) scripts/lesson_smoke.py --api "$(API)" --prompt-version ref --runs 1

# 第 1 课没有要埋的靶子。
lesson-01-setup:
	@echo '第 1 课没有要装的数据。上课前跑 make lesson-check N=01 和 make lesson-01-prepare。'

# 起开发用的假网关（不连百炼、不花钱），测预算、限流和管理接口：
#   make dev-gateway NAME=01 PORT=4101 DB_PORT=5501 [PHOENIX=http://host.docker.internal:6101]
# 再让后端连它：make dev-backend DB_PORT=5501 API_PORT=8101 GATEWAY_ENV=~/.fin-workbench-data/dev/01-gateway.env
dev-gateway:
	@test -n "$(NAME)" && test -n "$(PORT)" || { echo '请设置 NAME=名字 PORT=端口 DB_PORT=数据库端口'; exit 2; }
	scripts/dev_gateway.sh up "$(NAME)" "$(PORT)" "$(DB_PORT)" $(PHOENIX)
	scripts/dev_gateway.sh key "$(NAME)" "$(PORT)"

.PHONY: lesson-02-prepare lesson-02-setup

# 第 2 课课前：用备课的选项版提示词先抽约 40 份入库，再把一家公司最近 8 份都抽了（凑出同一轮的几个版本）。
# 可重跑，已经抽过的跳过。真调模型，约 0.07 美元。正式环境在后端容器里跑；
# 开发时：make lesson-02-prepare LOCAL=1 DB_PORT=5501
LESSON_02_LIMIT ?= 40
lesson-02-prepare:
ifdef LOCAL
	@set -a; [ -f "$(GATEWAY_ENV)" ] && . "$(GATEWAY_ENV)"; set +a; \
	export DATABASE_URL=postgresql://fw_app@127.0.0.1:$(DB_PORT)/workbench; \
	uv run python -m backend.lab.prepare --limit "$(LESSON_02_LIMIT)"
else
	$(COMPOSE) exec -T backend python -m backend.lab.prepare --limit "$(LESSON_02_LIMIT)"
endif

# 第 2 课没有要埋的靶子（错例从第 3 课开始埋）。
lesson-02-setup:
	@echo '第 2 课没有要装的数据。上课前跑 make lesson-02-prepare 和 make lesson-check N=02。'
