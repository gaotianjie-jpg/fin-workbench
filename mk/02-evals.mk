# 工作流 02：评测与选型（第 3 到 6 课）。会真调模型的目标都先打印预计费用。
# 环境同 dev-backend：缺省连 DB_PORT 上的一次性库；正式环境由主控先设好 DATABASE_URL 再调。

EVALS = scripts/evals.sh

.PHONY: extract-batch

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
