# 工作流 02：评测与选型（第 3 到 6 课）。会真调模型的目标都先打印预计费用，都可以断点续跑。
#
# 在哪儿跑：
#   正式环境（缺省）：命令在后端容器里跑，用的是正式库和正式网关。由主控执行。
#       make lesson-03-prepare
#   开发库：命令行上给了 DB_PORT 就在宿主机上跑，连那个端口上的一次性库，网关用备课密钥。
#       make lesson-03-prepare DB_PORT=5502
# 带数字的报告（对比表、选型表）写到仓库外：正式环境在 ~/.fin-workbench-data/archive/reports/02-evals/，
# 开发时在 ~/.fin-workbench-data/reports/02-evals/。

EVALS = scripts/evals.sh
EVALS_HOST = DB_PORT="$(DB_PORT)" GATEWAY_ENV="$(GATEWAY_ENV)" $(EVALS)
EVALS_PROD = $(COMPOSE) exec -T backend python -m backend.evals
EVALS_RUN = $(if $(findstring command,$(origin DB_PORT)),$(EVALS_HOST),$(EVALS_PROD))

.PHONY: extract-batch eval lesson-03-prepare lesson-03-setup lesson-04-prepare lesson-04-setup eval-compare \
	lesson-05-prepare lesson-05-setup switch-main-model lesson-06-prepare lesson-06-setup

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
	@$(EVALS_RUN) extract-batch \
	    $(if $(RESUME),--resume "$(RESUME)",--set "$(SET)" --prompt-version "$(VERSION)" --route "$(ROUTE)" --concurrency "$(CONCURRENCY)") \
	    $(if $(THINKING),--thinking) $(if $(DICT),--dict-version "$(DICT)") $(if $(SAVE),--save) \
	    $(if $(DRY),--dry-run) $(if $(PILOT),--pilot "$(PILOT)") $(if $(MAX_COST),--max-cost "$(MAX_COST)")

# 一键测基线：选提示词版本和路由，金标加日常银标各跑一遍，出成绩单并登记效果数字。
#   make eval VERSION=v1 [ROUTE=buyback] [THINKING=1] [FRESH=1] [LESSON=3]
# 同一版已经跑过的接着用（不重复花钱）；FRESH=1 重新真跑一遍，用来量两遍之间的波动。
LESSON ?= 3
eval:
	@$(EVALS_RUN) eval --prompt-version "$(VERSION)" --route "$(ROUTE)" --concurrency "$(CONCURRENCY)" \
	    --lesson "$(LESSON)" $(if $(THINKING),--thinking) $(if $(FRESH),--fresh) $(if $(DICT),--dict-version "$(DICT)")

# 第 3 课课前批处理（会真调模型，可断点续跑）：分层抽 20 份金标、用参考版提示词预填、
# 排银标候选池、两家模型各抽一遍凑银标。
#   make lesson-03-prepare [TARGET=200] [MAX_CANDIDATES=800] [SEED=20261211] [BEFORE=2026-07-01]
#   make lesson-03-prepare VERSION=ref-options DICT=<学员第 2 课定的字典版本>
# 金标和银标的答案要和学员被测的提示词用同一版字段字典：学员定了选项字典，就用带选项的参考版提示词
# ref-options 加 DICT=那一版来预填；VERSION 缺省是 ref（三格抄原文的 v0 字典）。
#   make lesson-03-prepare DRY=1        只抽样、估费用，不调模型
TARGET ?= 200
lesson-03-prepare:
	@$(EVALS_RUN) prepare-03 --prompt-version "$(VERSION)" --target "$(TARGET)" --concurrency "$(CONCURRENCY)" \
	    $(if $(DICT),--dict-version "$(DICT)") \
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

# 改动前后对比（第 5 课）：两版都测到（测过的不重跑），出 Markdown 对比表，同时写到仓库外的报告目录。
#   make eval-compare BASE=v1 NEW=v2 [ROUTE=buyback] [RERUN_BASE=1] [NO_RUN=1]
# RERUN_BASE=1 把改之前那版再真跑一遍，量同一版两遍之间的波动。
# 贴进合并请求（由主控执行）：scripts/post_eval_compare.sh <合并请求号>
eval-compare:
	@test -n "$(BASE)" && test -n "$(NEW)" || { echo '请设置 BASE=改之前的版本 NEW=改之后的版本，例如 make eval-compare BASE=v1 NEW=v2'; exit 2; }
	@$(EVALS_RUN) eval-compare --base "$(BASE)" --new "$(NEW)" --route "$(ROUTE)" --concurrency "$(CONCURRENCY)" \
	    $(if $(THINKING),--thinking) $(if $(RERUN_BASE),--rerun-base) $(if $(NO_RUN),--no-run) $(if $(OUT),--out "$(OUT)")

# 第 5 课课前批处理：把学员的 v1 在金标和银标上测两遍（第二遍量波动），课上改出 v2 后只需再测 v2。
#   make lesson-05-prepare [BASE=v1]
lesson-05-prepare:
	@$(EVALS_RUN) eval --prompt-version "$(or $(BASE),v1)" --route "$(ROUTE)" --concurrency "$(CONCURRENCY)" --lesson 5
	@$(EVALS_RUN) eval-compare --base "$(or $(BASE),v1)" --new "$(or $(BASE),v1)" --route "$(ROUTE)" \
	    --concurrency "$(CONCURRENCY)" --rerun-base

# 第 5 课不用装靶子：错例来自真跑出来的成绩单。
lesson-05-setup:
	@echo '第 5 课不用装靶子。课前跑 make lesson-05-prepare，再跑 make lesson-check N=05。'

# 换主力模型只改配置（第 6 课）：把网关配置里 buyback 背后的型号换成某条候选路由指的那一款，
# 只改 model 那一行，然后让网关重新读配置（重启网关容器）。程序一行不改，换完重跑基线。
#   make switch-main-model ROUTE=qwen-flash                 正式网关（由主控执行）
#   make switch-main-model ROUTE=qwen-flash DRY=1           只看会改成什么
#   开发用的假网关（scripts/dev_mock_gateway.sh）再加三个参数：
#   GATEWAY_CONFIG=<配置副本> GATEWAY_CONTAINER=fwdev-02-litellm GATEWAY_URL=http://127.0.0.1:4102
# 退回：make switch-main-model ROUTE=qwen-plus（qwen-plus 一直指着原来的 qwen3.7-plus）。
GATEWAY_CONFIG ?= infra/litellm/config.yaml
GATEWAY_URL ?= http://127.0.0.1:4000
switch-main-model:
	@uv run python -m backend.evals switch-main-model --route "$(ROUTE)" --config "$(GATEWAY_CONFIG)" $(if $(DRY),--dry-run)
	@$(if $(DRY),true,COMPOSE_CMD='$(COMPOSE)' scripts/reload_gateway.sh "$(GATEWAY_URL)" $(if $(GATEWAY_CONTAINER),"$(GATEWAY_CONTAINER)"))

# 第 6 课课前批处理（会真调模型，可续跑）：候选模型在金标上各跑 RUNS 遍、银标前 SILVER_LIMIT 份各跑一遍。
#   make lesson-06-prepare VERSION=v2 [RUNS=3] [SILVER_LIMIT=50] [CANDIDATES=qwen-plus,qwen-flash] [DRY=1]
# 同样参数跑完过的不重跑，只按现在的答案重新算；FRESH=1 才从头真跑一次。
# 候选代号：qwen-plus、qwen-plus-thinking（开思考）、qwen-max、qwen-flash、deepseek-pro、deepseek-flash。
RUNS ?= 3
SILVER_LIMIT ?= 50
lesson-06-prepare:
	@$(EVALS_RUN) prepare-06 --prompt-version "$(VERSION)" --runs "$(RUNS)" --silver-limit "$(SILVER_LIMIT)" \
	    --concurrency "$(CONCURRENCY)" $(if $(CANDIDATES),--candidates "$(CANDIDATES)") $(if $(DRY),--dry-run) $(if $(FRESH),--fresh)

# 第 6 课不用装靶子。换主力模型的演示用 make switch-main-model。
lesson-06-setup:
	@echo '第 6 课不用装靶子。课前跑 make lesson-06-prepare VERSION=v2，再跑 make lesson-check N=06。'
