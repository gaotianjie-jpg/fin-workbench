.PHONY: market-backfill market-daily

# 缺省仅连工作流 04 的一次性库。其他目标库由主控显式传 DATABASE_URL。
market-backfill:
	@test -n "$$START" && test -n "$$END" || { echo '请给 START 和 END，格式 YYYY-MM-DD'; exit 2; }
	@DATABASE_URL="$${DATABASE_URL:-postgresql://fw_app@127.0.0.1:5504/workbench}" uv run --locked python -m backend.market \
	    --start "$$START" --end "$$END" $(if $(MARKET_LIMIT),--limit "$(MARKET_LIMIT)") $(if $(SYMBOLS),--symbols "$(SYMBOLS)")

market-daily:
	@DATABASE_URL="$${DATABASE_URL:-postgresql://fw_app@127.0.0.1:5504/workbench}" uv run --locked python -m backend.market \
	    --daily $(if $(MARKET_LIMIT),--limit "$(MARKET_LIMIT)") $(if $(SYMBOLS),--symbols "$(SYMBOLS)")
