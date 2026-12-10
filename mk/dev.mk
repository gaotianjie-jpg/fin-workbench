# 本机开发用的目标（底座工作流）。别的工作流照这个样子加自己的 mk/<工作流>.mk：
# 目标名带上工作流或课次前缀（如 lesson-07-prepare），免得和别人撞名；
# 要调 compose 一律写 $(COMPOSE)，要调 Python 写 $(PYTHON) 或 uv run。

.PHONY: dev-backend dev-web extract-sample

# 起开发后端：make dev-backend DB_PORT=5507 API_PORT=8107
# 连 scripts/dev_db.sh 起的一次性库，网关密钥从仓库外的备课密钥文件载入（不读 .env）。
DB_PORT ?= 5500
API_PORT ?= 8100
WEB_PORT ?= 3100
GATEWAY_ENV ?= $(HOME)/.fin-workbench-data/dev/gateway.env
dev-backend:
	@set -a; [ -f "$(GATEWAY_ENV)" ] && . "$(GATEWAY_ENV)"; set +a; \
	export DATABASE_URL=postgresql://fw_app@127.0.0.1:$(DB_PORT)/workbench \
	       ANALYST_DATABASE_URL=postgresql://ro_analyst@127.0.0.1:$(DB_PORT)/workbench \
	       COST_DATABASE_URL=postgresql://fw_app@127.0.0.1:$(DB_PORT)/litellm; \
	exec uv run uvicorn backend.main:app --host 127.0.0.1 --port $(API_PORT) --reload --reload-dir backend

# 起网页开发服务器：make dev-web WEB_PORT=3107 API_PORT=8107（先在 web/ 里 npm ci）
dev-web:
	cd web && BACKEND_URL=http://127.0.0.1:$(API_PORT) \
	    LITELLM_HEALTH_URL=http://127.0.0.1:4000/health/liveliness \
	    PHOENIX_HEALTH_URL=http://127.0.0.1:6006/healthz NEXT_TELEMETRY_DISABLED=1 \
	    npx next dev -H 127.0.0.1 -p $(WEB_PORT)

# 用少量真实公告试抽，报核对通过率、token、费用、耗时：
#   make extract-sample VERSION=ref LIMIT=8 [ROUTE=buyback-deepseek] [ARGS="--record --lesson 2"]
# 会真调模型（每份约 0.0013 美元）。环境变量同 dev-backend。
VERSION ?= ref
LIMIT ?= 8
extract-sample:
	@set -a; [ -f "$(GATEWAY_ENV)" ] && . "$(GATEWAY_ENV)"; set +a; \
	export DATABASE_URL=$${DATABASE_URL:-postgresql://fw_app@127.0.0.1:$(DB_PORT)/workbench}; \
	uv run python -m backend.extraction --prompt-version "$(VERSION)" --limit "$(LIMIT)" \
	    $(if $(ROUTE),--route "$(ROUTE)") $(ARGS)
