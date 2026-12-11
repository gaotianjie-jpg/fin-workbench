.PHONY: lesson-08-setup lesson-08-clear lesson-08-probe lesson-08-stats lesson-08-prepare
PIT_DATABASE = DATABASE_URL="$${DATABASE_URL:-postgresql://fw_app@127.0.0.1:5503/workbench}"
lesson-08-setup lesson-08-clear lesson-08-probe lesson-08-stats:
	@$(PIT_DATABASE) ANALYST_DATABASE_URL="$${ANALYST_DATABASE_URL:-postgresql://ro_analyst@127.0.0.1:5503/workbench}" \
	 uv run python -m backend.pit $(patsubst lesson-08-%,%,$@)

lesson-08-prepare:
	@set -a; . "$(GATEWAY_ENV)"; set +a; \
	 $(PIT_DATABASE) uv run python -m backend.pit.prepare $(ARGS)

# 用底座已有命令复算目录登记值。此演示目标固定使用一次性开发库。
.PHONY: lesson-08-recompute
lesson-08-recompute:
	@DATABASE_URL=postgresql://fw_app@127.0.0.1:5503/workbench uv run python -m backend.catalog.recompute
