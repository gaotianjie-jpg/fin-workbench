# 第 9 课；宿主机调用。可显式传 DATABASE_URL、GOLD、SNAPSHOT、FAILURE_LOG。
SOURCES_DB ?= postgresql://fw_app@127.0.0.1:5504/workbench
SOURCES_PY = DATABASE_URL="$${DATABASE_URL:-$(SOURCES_DB)}" uv run python
GOLD ?= $(HOME)/.fin-workbench-data/reports/04/tables/gold.json
SNAPSHOT ?= $(HOME)/.fin-workbench-data/reports/04/probe/repurchase_em.csv
REF_SAMPLE ?= $(HOME)/.fin-workbench-data/reports/04/ref-sample.jsonl

.PHONY: lesson-09-setup lesson-09-prepare lesson-09-metrics lesson-09-extract archive-inventory

lesson-09-setup:
	$(SOURCES_PY) -m backend.parsing setup --gold "$(GOLD)"
	$(SOURCES_PY) -m backend.reconciliation.seed --path "$(REF_SAMPLE)"
	$(SOURCES_PY) -m backend.reconciliation --snapshot "$(SNAPSHOT)"

# 重新抽取同一组公告可传 DRY=1 估算，RESUME=运行编号断点续跑。密钥由调用方提供。
lesson-09-extract:
	@set -eu; ids=""; \
	if [ -z "$(RESUME)" ]; then \
	    ids=$$($(SOURCES_PY) -m backend.reconciliation.seed --path "$(REF_SAMPLE)" --ids); \
	fi; \
	DATABASE_URL="$${DATABASE_URL:-$(SOURCES_DB)}" $(MAKE) extract-batch \
	    DB_PORT=5504 GATEWAY_ENV=/dev/null SET="ids:$$ids" SAVE=1

archive-inventory:
	$(SOURCES_PY) -m backend.archive.inventory $(if $(FAILURE_LOG),--failure-log "$(FAILURE_LOG)") $(if $(ARCHIVE_LIMIT),--limit "$(ARCHIVE_LIMIT)")

lesson-09-prepare: lesson-09-setup archive-inventory
	$(SOURCES_PY) -m backend.parsing prepare --gold "$(GOLD)"

lesson-09-metrics:
	$(SOURCES_PY) -m backend.reconciliation --snapshot "$(SNAPSHOT)"
	$(SOURCES_PY) -m backend.parsing metrics

.PHONY: lesson-09-catalog-audit
lesson-09-catalog-audit:
	$(SOURCES_PY) -m backend.archive.catalog_audit $(if $(CATALOG_AUDIT_LOG),--log "$(CATALOG_AUDIT_LOG)")
