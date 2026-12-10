# 工作流 02：评测与选型（第 3 到 6 课）。会真调模型的目标都先打印预计费用。
# 环境同 dev-backend：缺省连 DB_PORT 上的一次性库；正式环境由主控先设好 DATABASE_URL 再调。

EVALS = scripts/evals.sh

.PHONY: extract-batch eval lesson-03-prepare lesson-03-setup lesson-04-prepare lesson-04-setup

# 批量抽取（可断点续跑）：
#   make extract-batch SET=200 VERSION=ref ROUTE=buyback [CONCURRENCY=4] [THINKING=1] [DICT=版本]
#   make extract-batch SET=all VERSION=v2 SAVE=1          全量抽取并入库
#   make extract-batch SET=all DRY=1                      只估费用和时间
#   make extract-batch RESUME=<运行编号>                   续跑
# SET 可以是：gold、silver、silver-holdout、pool[:N]、数量 N、all、ids:编号,编号
SET ?= 20
ROUTE ?= buyback
CONCURRENCY ?= 4
extract-batch:
	@DB_PORT="$(DB_PORT)" GATEWAY_ENV="$(GATEWAY_ENV)" $(EVALS) extract-batch \
	    $(if $(RESUME),--resume "$(RESUME)",--set "$(SET)" --prompt-version "$(VERSION)" --route "$(ROUTE)" --concurrency "$(CONCURRENCY)") \
	    $(if $(THINKING),--thinking) $(if $(DICT),--dict-version "$(DICT)") $(if $(SAVE),--save) \
	    $(if $(DRY),--dry-run) $(if $(PILOT),--pilot "$(PILOT)") $(if $(MAX_COST),--max-cost "$(MAX_COST)")

EVALS_RUN = DB_PORT="$(DB_PORT)" GATEWAY_ENV="$(GATEWAY_ENV)" $(EVALS)

# 一键测基线：选提示词版本和路由，金标加日常银标各跑一遍，出成绩单并登记效果数字。
#   make eval VERSION=v1 [ROUTE=buyback] [THINKING=1] [FRESH=1] [LESSON=3]
# 同一版已经跑过的接着用（不重复花钱）；FRESH=1 重新真跑一遍，用来量两遍之间的波动。
LESSON ?= 3
eval:
	@$(EVALS_RUN) eval --prompt-version "$(VERSION)" --route "$(ROUTE)" --concurrency "$(CONCURRENCY)" \
	    --lesson "$(LESSON)" $(if $(THINKING),--thinking) $(if $(FRESH),--fresh)

# 第 3 课课前批处理（会真调模型，可断点续跑）：分层抽 20 份金标、用参考版提示词预填、
# 排银标候选池、两家模型各抽一遍凑银标。
#   make lesson-03-prepare [TARGET=200] [MAX_CANDIDATES=800] [SEED=20261211] [BEFORE=2026-07-01]
#   make lesson-03-prepare DRY=1        只抽样、估费用，不调模型
TARGET ?= 200
lesson-03-prepare:
	@$(EVALS_RUN) prepare-03 --target "$(TARGET)" --concurrency "$(CONCURRENCY)" \
	    $(if $(SEED),--seed "$(SEED)") $(if $(BEFORE),--before "$(BEFORE)") \
	    $(if $(MAX_CANDIDATES),--max-candidates "$(MAX_CANDIDATES)") $(if $(POOL),--pool-size "$(POOL)") \
	    $(if $(PREFILL_ROUTE),--prefill-route "$(PREFILL_ROUTE)") $(if $(MAIN_ROUTE),--main-route "$(MAIN_ROUTE)") \
	    $(if $(SECOND_ROUTE),--second-route "$(SECOND_ROUTE)") $(if $(DRY),--dry-run)

# 第 3 课装靶子（不调模型）：在金标预填里埋错例。埋过就不再埋。
#   make lesson-03-setup [TRAPS=8] [SEED=20261211]
lesson-03-setup:
	@$(EVALS_RUN) setup-03 $(if $(TRAPS),--traps "$(TRAPS)") $(if $(SEED),--seed "$(SEED)")

# 第 4 课课前批处理（会真调模型，可续跑）：拿学员的 v1 对 10 份没有答案的新公告跑四种核查
# （课上学员就对着这一批判对错），再让两家模型在金标上互相当评委。
#   make lesson-04-prepare VERSION=v1 [SIZE=10] [JUDGE=deepseek-flash] [SKIP_BIAS=1] [BIAS_LIMIT=20]
SIZE ?= 10
lesson-04-prepare:
	@$(EVALS_RUN) prepare-04 --prompt-version "$(VERSION)" --route "$(ROUTE)" \
	    --size "$(SIZE)" --concurrency "$(CONCURRENCY)" $(if $(JUDGE),--judge-route "$(JUDGE)") \
	    $(if $(BIAS_AUTHORS),--bias-authors "$(BIAS_AUTHORS)") $(if $(BIAS_LIMIT),--bias-limit "$(BIAS_LIMIT)") \
	    $(if $(SKIP_BIAS),--skip-bias)

# 第 4 课没有要埋的靶子：错误分级清单用建议稿起步，学员在网页上改。留这个目标是为了各课命令整齐。
lesson-04-setup:
	@echo '第 4 课不用装靶子。课前跑 make lesson-04-prepare，再跑 make lesson-check N=04。'
