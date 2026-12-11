# 和评测命令一样，教室环境使用后端容器；开发机执行 make <目标> DB_PORT=5506。
# 也支持原有调度显式传入的 DATABASE_URL 或 PREDICT_DB。
ifneq ($(strip $(filter-out file undefined,$(origin DB_PORT)) $(DATABASE_URL) $(PREDICT_DB)),)
PREDICT_DB ?= postgresql://fw_app@127.0.0.1:$(DB_PORT)/workbench
PREDICT = DATABASE_URL="$${DATABASE_URL:-$(PREDICT_DB)}" UV_CACHE_DIR="$${UV_CACHE_DIR:-$(CURDIR)/.uv-cache}" uv run --locked python -m backend.predict
PREDICT_GATEWAY = set -a; [ ! -f "$(GATEWAY_ENV)" ] || . "$(GATEWAY_ENV)"; set +a
else
PREDICT = $(COMPOSE) exec -T backend python -m backend.predict
PREDICT_GATEWAY = :
endif
PREDICT_POOL ?= first_plan
PREDICT_FEATURES ?= title
MEMORY_LIMIT ?= 6
MEMORY_REPEATS ?= 1
MEMORY_BATCH ?=
MEMORY_ROUTE ?= qwen-flash
MEMORY_OPTIONS = $(if $(MEMORY_BATCH),--batch $(MEMORY_BATCH)) --limit $(MEMORY_LIMIT) --repeats $(MEMORY_REPEATS) --route $(MEMORY_ROUTE)

.PHONY: lesson-11-prepare lesson-11-setup lesson-12-prepare lesson-12-setup predict-register settle ledger-verify ledger-recheck predict-memory predict-open

# 课前默认备好两种登记口径；显式给 PREDICT_POOL 时只跑该池。
PREDICT_LESSON_POOLS = $(if $(filter file,$(origin PREDICT_POOL)),first_plan all,$(PREDICT_POOL))
lesson-11-prepare:
	@set -e; for pool in $(PREDICT_LESSON_POOLS); do \
		$(PREDICT) prepare --pool "$$pool" --features $(PREDICT_FEATURES); done
lesson-11-setup:
	$(PREDICT) setup11 --pool $(PREDICT_POOL) --features $(PREDICT_FEATURES)
lesson-12-prepare: lesson-11-prepare
	@set -e; $(PREDICT_GATEWAY); for pool in $(PREDICT_LESSON_POOLS); do \
		$(PREDICT) checks --pool "$$pool" --features $(PREDICT_FEATURES); \
		$(PREDICT) memory --pool "$$pool" --features $(PREDICT_FEATURES) $(MEMORY_OPTIONS); done
lesson-12-setup:
	@set -e; for pool in $(PREDICT_LESSON_POOLS); do \
		$(PREDICT) report --pool "$$pool" --features $(PREDICT_FEATURES); done
predict-register:
	@$(PREDICT_GATEWAY); \
	$(PREDICT) register --features $(PREDICT_FEATURES) --route $(MEMORY_ROUTE)
settle:
	$(PREDICT) settle
ledger-verify:
	$(PREDICT) verify
ledger-recheck:
	$(PREDICT) recheck
predict-open:
	$(PREDICT) open --pool $(PREDICT_POOL) --features $(PREDICT_FEATURES)
predict-memory:
	@$(PREDICT_GATEWAY); \
	$(PREDICT) memory --pool $(PREDICT_POOL) --features $(PREDICT_FEATURES) $(MEMORY_OPTIONS)


# 增强版使用同一切分内有行情、有原件的公告，由 02 的 runner 分批核对并保存。
# make predict-extract DRY=1 查看名单；重复执行 predict-extract 复用已处理的公告。
.PHONY: predict-extract
predict-extract:
	@$(PREDICT_GATEWAY); \
	$(PREDICT) extract --route "$(ROUTE)" --version "$(VERSION)" $(if $(DICT),--dictionary "$(DICT)") $(if $(DRY),--dry-run)

.PHONY: predict-recompute
predict-recompute:
	$(PREDICT) recompute --pool $(PREDICT_POOL) --features $(PREDICT_FEATURES)
