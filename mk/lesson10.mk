# 默认使用本工作流的开发库与已归档输入；正式环境通过 DATABASE_URL 指定。
LESSON10_DB = postgresql://fw_app@127.0.0.1:5505/workbench
DAY ?= 2026-11-16
MODE ?= archive
SLOT ?= 08:00
.PHONY: lesson-10-prepare lesson-10-setup lesson-10-idempotency
lesson-10-prepare lesson-10-setup lesson-10-idempotency:
	@DATABASE_URL="$${DATABASE_URL:-$(LESSON10_DB)}" uv run python -m backend.scheduling.batch $(patsubst lesson-10-%,%,$@) --day "$(DAY)" --mode "$(MODE)" --slot "$(SLOT)"

.PHONY: lesson-10-classroom
lesson-10-classroom:
	@scripts/lesson10_classroom.sh
