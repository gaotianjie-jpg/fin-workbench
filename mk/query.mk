# 第七课。默认使用 03 的一次性库，主控部署时可显式指定两个数据库连接。
.PHONY: lesson-07-prepare lesson-07-setup lesson-07-answers
lesson-07-prepare lesson-07-setup lesson-07-answers:
	@set -a; if [ -f "$(GATEWAY_ENV)" ]; then . "$(GATEWAY_ENV)"; fi; set +a; \
	export DATABASE_URL=$${DATABASE_URL:-postgresql://fw_app@127.0.0.1:5503/workbench} \
	       ANALYST_DATABASE_URL=$${ANALYST_DATABASE_URL:-postgresql://ro_analyst@127.0.0.1:5503/workbench}; \
	uv run python -m backend.query $(@:lesson-07-%=%) $(if $(QUERY_LIMIT),--limit $(QUERY_LIMIT))

.PHONY: lesson-07-sample
lesson-07-prepare: lesson-07-sample
lesson-07-sample:
	@set -a; if [ -f "$(GATEWAY_ENV)" ]; then . "$(GATEWAY_ENV)"; fi; set +a; \
	export DATABASE_URL=$${DATABASE_URL:-postgresql://fw_app@127.0.0.1:5503/workbench}; \
	uv run python -m backend.pit.prepare --query-sample
