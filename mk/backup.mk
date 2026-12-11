# PostgreSQL 18 客户端优先使用 PATH，无客户端时使用本机已有的 pgvector:pg18 镜像。
# 正式工作台由主控在宿主机提供 FW_BACKUP_DATABASE_URL（建表账号），开发库由 DATABASE_URL 自动识别。
.PHONY: backup restore-drill backup-clean lesson-10-backup-worker
backup restore-drill backup-clean:
	@uv run python -m backend.scheduling.backup $@

lesson-10-backup-worker:
	@uv run python -m backend.scheduling.backup_worker
