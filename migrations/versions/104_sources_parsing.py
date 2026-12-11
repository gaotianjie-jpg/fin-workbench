"""第九课的行情断点、归档盘点、对账快照和解析评测。"""

from alembic import op

revision = "104_sources_parsing"
down_revision = "103_query_pit"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE market_backfill_done (
            security_code text NOT NULL, start_date date NOT NULL,
            end_date date NOT NULL CHECK(end_date >= start_date), provider text NOT NULL,
            row_count integer NOT NULL CHECK(row_count > 0),
            recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY(security_code, start_date, end_date, provider)
        );
        GRANT SELECT ON pit_daily_market TO fw_app;
        GRANT INSERT (security_code,trade_date,adjusted_close,turnover,sw_level1_industry,industry_index_level)
            ON pit_daily_market TO fw_app;
        CREATE TABLE archive_inventory (
            archive_year integer NOT NULL, sha256 text NOT NULL,
            bytes bigint NOT NULL CHECK(bytes>0), has_text boolean NOT NULL,
            inspected_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY (archive_year,sha256)
        );
        CREATE TABLE archive_download_failures (
            announcement_id text REFERENCES raw_announcements NOT NULL, reason text NOT NULL,
            recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY (announcement_id, reason)
        );
        CREATE TABLE parser_gold_sets (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, digest text UNIQUE NOT NULL,
            tables_json jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT clock_timestamp()
        );
        CREATE TABLE parser_results (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, sha256 text NOT NULL,
            engine text NOT NULL, version text NOT NULL, document jsonb NOT NULL,
            elapsed_seconds double precision NOT NULL CHECK(elapsed_seconds >= 0),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(), UNIQUE(sha256,engine,version)
        );
        CREATE TABLE parser_choices (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            engine text NOT NULL CHECK(engine IN ('pdfplumber','docling')),
            role_code text NOT NULL REFERENCES staff_roles(code),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp()
        );
    """)
    for table, columns in {
        "archive_inventory": "archive_year,sha256,bytes,has_text",
        "archive_download_failures": "announcement_id,reason",
        "market_backfill_done": "security_code,start_date,end_date,provider,row_count",
        "parser_gold_sets": "digest,tables_json",
        "parser_results": "sha256,engine,version,document,elapsed_seconds",
        "parser_choices": "engine,role_code",
    }.items():
        op.execute(f"GRANT SELECT ON {table} TO fw_app,ro_analyst")
        op.execute(f"GRANT INSERT ({columns}) ON {table} TO fw_app")
        op.execute(f"""CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE OR TRUNCATE ON {table}
            FOR EACH STATEMENT EXECUTE FUNCTION public.deny_history_change()""")
    op.execute("""
        CREATE TABLE reconciliation_runs (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            signature text NOT NULL UNIQUE,
            start_date date NOT NULL,
            end_date date NOT NULL CHECK (end_date >= start_date),
            observed_at timestamptz NOT NULL,
            recorded_at timestamptz NOT NULL DEFAULT statement_timestamp(),
            source jsonb NOT NULL
        );
        CREATE TABLE reconciliation_details (
            run_id bigint NOT NULL REFERENCES reconciliation_runs,
            code text NOT NULL,
            report_day date NOT NULL,
            status text NOT NULL CHECK (status IN ('matched','ours_only','theirs_only','different')),
            announcement_ids text[] NOT NULL,
            comparison jsonb NOT NULL,
            PRIMARY KEY (run_id, code, report_day)
        );
        CREATE INDEX reconciliation_status_page ON reconciliation_details
            (run_id, status, report_day DESC, code);
        CREATE TABLE reconciliation_reviews (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            run_id bigint NOT NULL,
            code text NOT NULL,
            report_day date NOT NULL,
            reason text NOT NULL CHECK (reason IN ('extraction','definition','lag','unpaired')),
            role_code text NOT NULL REFERENCES staff_roles(code),
            recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            FOREIGN KEY (run_id, code, report_day) REFERENCES reconciliation_details
        );
        CREATE INDEX reconciliation_review_lookup ON reconciliation_reviews
            (run_id,code,report_day,recorded_at DESC,id DESC);
        GRANT SELECT ON reconciliation_runs,reconciliation_details,reconciliation_reviews TO fw_app,ro_analyst;
        GRANT INSERT (signature,start_date,end_date,observed_at,source) ON reconciliation_runs TO fw_app;
        GRANT INSERT (run_id,code,report_day,status,announcement_ids,comparison) ON reconciliation_details TO fw_app;
        GRANT INSERT (run_id,code,report_day,reason,role_code) ON reconciliation_reviews TO fw_app;
        CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE OR TRUNCATE ON reconciliation_runs
            FOR EACH STATEMENT EXECUTE FUNCTION public.deny_history_change();
        CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE OR TRUNCATE ON reconciliation_details
            FOR EACH STATEMENT EXECUTE FUNCTION public.deny_history_change();
        CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE OR TRUNCATE ON reconciliation_reviews
            FOR EACH STATEMENT EXECUTE FUNCTION public.deny_history_change();
    """)


def downgrade():
    op.execute("DROP TABLE reconciliation_reviews, reconciliation_details, reconciliation_runs")
    op.execute("""
        DROP TABLE parser_choices, parser_results, parser_gold_sets, archive_download_failures,
            archive_inventory, market_backfill_done;
        REVOKE SELECT ON pit_daily_market FROM fw_app;
        REVOKE INSERT (security_code,trade_date,adjusted_close,turnover,sw_level1_industry,industry_index_level)
            ON pit_daily_market FROM fw_app
    """)
