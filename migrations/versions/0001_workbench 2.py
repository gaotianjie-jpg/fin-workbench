"""建立公告目录、时点事件、行情、账本、结算及用户岗位。

业务表、派生字段和授权均在同一事务内建立。
"""

from alembic import op

revision = "0001_workbench"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute("""
        DO $$ BEGIN
            IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'fw_app') THEN
                CREATE ROLE fw_app LOGIN;
            END IF;
            IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'ro_analyst') THEN
                CREATE ROLE ro_analyst LOGIN;
            END IF;
        END; $$
    """)
    op.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
    op.execute("GRANT USAGE ON SCHEMA public TO fw_app, ro_analyst")
    op.execute("""
        CREATE TABLE staff_roles (
            code text PRIMARY KEY,
            name text UNIQUE NOT NULL
        )
    """)
    op.execute("""
        INSERT INTO staff_roles (code, name) VALUES
        ('research', '研究员'), ('investment_banking', '投行'),
        ('compliance', '合规'), ('product', '产品负责人')
    """)
    op.execute("""
        CREATE TABLE app_users (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            username text NOT NULL UNIQUE,
            role_code text NOT NULL REFERENCES staff_roles(code)
        )
    """)
    op.execute("""
        CREATE TABLE raw_announcements (
            announcement_id text PRIMARY KEY,
            security_code text NOT NULL CHECK (security_code ~ '^[0-9]{6}[.](SH|SZ|BJ)$'),
            security_name text NOT NULL,
            exchange text NOT NULL CHECK (exchange IN ('SH','SZ','BJ')),
            title text NOT NULL,
            topic text NOT NULL,
            official_url text NOT NULL,
            local_path text,
            sha256 text CHECK (sha256 ~ '^[0-9a-f]{64}$'),
            reconciliation_status text NOT NULL DEFAULT 'pending',
            event_at timestamptz,
            announcement_time_ms bigint NOT NULL,
            announced_at timestamptz NOT NULL,
            ingested_at timestamptz NOT NULL DEFAULT now(),
            available_at timestamptz NOT NULL,
            CHECK (right(security_code, 2) = exchange),
            CHECK ((local_path IS NULL) = (sha256 IS NULL)),
            UNIQUE (announcement_id, security_code, available_at)
        )
    """)
    op.execute("""
        CREATE INDEX raw_announcements_publication
        ON raw_announcements (announced_at DESC, announcement_id DESC)
    """)
    op.execute("""
        CREATE TABLE kb_document_chunks (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            announcement_id text NOT NULL REFERENCES raw_announcements,
            chunk_type text NOT NULL CHECK (chunk_type IN ('text', 'table')),
            page_number integer NOT NULL CHECK (page_number > 0),
            section_path text[] NOT NULL DEFAULT '{}',
            content text NOT NULL,
            embedding vector(1024),
            keywords tsvector,
            allowed_roles text[] NOT NULL DEFAULT '{}',
            effective_at timestamptz NOT NULL,
            expires_at timestamptz CHECK (expires_at > effective_at)
        )
    """)
    op.execute("CREATE INDEX kb_keywords ON kb_document_chunks USING gin (keywords)")
    op.execute("""
        CREATE TABLE pit_buyback_events (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            announcement_id text NOT NULL,
            security_code text NOT NULL,
            first_plan_date date,
            revision integer NOT NULL CHECK (revision > 0),
            stage text,
            purpose text,
            funding_source text,
            amount_lower numeric CHECK (amount_lower >= 0),
            amount_upper numeric CHECK (amount_upper >= 0),
            price_cap numeric CHECK (price_cap >= 0),
            repurchased_amount numeric CHECK (repurchased_amount >= 0),
            prompt_version text NOT NULL,
            model text NOT NULL,
            evidence jsonb NOT NULL CHECK (jsonb_typeof(evidence) = 'object'),
            available_at timestamptz NOT NULL,
            CHECK (amount_upper >= amount_lower),
            FOREIGN KEY (announcement_id, security_code, available_at)
                REFERENCES raw_announcements(announcement_id, security_code, available_at),
            UNIQUE(announcement_id, prompt_version, model)
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX pit_round_revision
        ON pit_buyback_events(security_code, first_plan_date, revision)
        WHERE first_plan_date IS NOT NULL
    """)
    op.execute("""
        CREATE UNIQUE INDEX pit_unlinked_revision
        ON pit_buyback_events(announcement_id, revision) WHERE first_plan_date IS NULL
    """)
    op.execute("""
        CREATE FUNCTION public.assign_buyback_revision() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        BEGIN
            IF NEW.first_plan_date IS NULL THEN
                PERFORM pg_advisory_xact_lock(hashtextextended(NEW.announcement_id, 1));
                SELECT coalesce(max(revision), 0) + 1 INTO NEW.revision
                FROM public.pit_buyback_events
                WHERE announcement_id = NEW.announcement_id AND first_plan_date IS NULL;
            ELSE
                PERFORM pg_advisory_xact_lock(hashtextextended(
                    NEW.security_code || to_char(NEW.first_plan_date, 'YYYYMMDD'), 2));
                SELECT coalesce(max(revision), 0) + 1 INTO NEW.revision
                FROM public.pit_buyback_events
                WHERE security_code = NEW.security_code AND first_plan_date = NEW.first_plan_date;
            END IF;
            RETURN NEW;
        END; $$
    """)
    op.execute("""
        CREATE TRIGGER assign_revision BEFORE INSERT ON pit_buyback_events
        FOR EACH ROW EXECUTE FUNCTION public.assign_buyback_revision()
    """)
    op.execute("""
        CREATE FUNCTION public.fn_get_buyback_as_of(cutoff timestamptz)
        RETURNS SETOF public.pit_buyback_events
        LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
            SELECT DISTINCT ON (
                e.security_code, e.first_plan_date,
                CASE WHEN e.first_plan_date IS NULL THEN e.announcement_id END
            ) e.*
            FROM public.pit_buyback_events e JOIN public.raw_announcements a USING (announcement_id)
            WHERE e.available_at <= cutoff
            ORDER BY e.security_code, e.first_plan_date,
                CASE WHEN e.first_plan_date IS NULL THEN e.announcement_id END,
                e.available_at DESC, a.announced_at DESC, e.revision DESC, e.id DESC
        $$
    """)
    op.execute("""
        CREATE TABLE pit_daily_market (
            security_code text NOT NULL CHECK (security_code ~ '^[0-9]{6}[.](SH|SZ|BJ)$'),
            trade_date date NOT NULL,
            adjusted_close numeric NOT NULL CHECK (adjusted_close >= 0),
            turnover numeric NOT NULL CHECK (turnover >= 0),
            sw_level1_industry text NOT NULL,
            industry_index_level numeric NOT NULL CHECK (industry_index_level >= 0),
            available_at timestamptz GENERATED ALWAYS AS
                ((trade_date + time '16:30') AT TIME ZONE 'Asia/Shanghai') STORED,
            PRIMARY KEY (security_code, trade_date)
        )
    """)
    create_ledger()
    set_permissions()


def create_ledger():
    op.execute("""
        CREATE TABLE prediction_signal_ledger (
            id bigint PRIMARY KEY,
            event_id bigint NOT NULL REFERENCES pit_buyback_events,
            registered_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            target text NOT NULL,
            horizon_days integer NOT NULL CHECK (horizon_days IN (1, 5, 20)),
            probability numeric NOT NULL CHECK (probability BETWEEN 0 AND 1),
            model_version text NOT NULL,
            previous_hash text NOT NULL UNIQUE CHECK (previous_hash ~ '^[0-9a-f]{64}$'),
            row_hash text NOT NULL CHECK (row_hash ~ '^[0-9a-f]{64}$'),
            UNIQUE(id, probability)
        )
    """)
    op.execute("""
        CREATE FUNCTION public.seal_signal() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        DECLARE
            last_id bigint;
            last_hash text;
            body text;
        BEGIN
            IF NEW.registered_at <= (SELECT available_at FROM public.pit_buyback_events
                                      WHERE id = NEW.event_id) THEN
                RAISE EXCEPTION '登记时间必须晚于事件可用时间';
            END IF;
            PERFORM pg_advisory_xact_lock(74691, 1);
            SELECT id, row_hash INTO last_id, last_hash
            FROM public.prediction_signal_ledger ORDER BY id DESC LIMIT 1;
            NEW.id := coalesce(last_id, 0) + 1;
            NEW.previous_hash := coalesce(last_hash, repeat('0', 64));
            -- 与 backend/ledger.py 共用输入顺序、UTC 微秒格式及 UTF-8 字节数前缀。
            SELECT string_agg(octet_length(convert_to(v, 'UTF8'))::text || ':' || v, ''
                              ORDER BY ord) INTO body
            FROM unnest(ARRAY[
                NEW.id::text, NEW.event_id::text,
                to_char(NEW.registered_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
                NEW.target, NEW.horizon_days::text, trim_scale(NEW.probability)::text,
                NEW.model_version
            ]) WITH ORDINALITY AS fields(v, ord);
            NEW.row_hash := encode(sha256(convert_to(NEW.previous_hash || body, 'UTF8')), 'hex');
            RETURN NEW;
        END; $$
    """)
    op.execute("""
        CREATE TRIGGER seal_signal BEFORE INSERT ON prediction_signal_ledger
        FOR EACH ROW EXECUTE FUNCTION public.seal_signal()
    """)
    op.execute("""
        CREATE TABLE prediction_settlements (
            ledger_id bigint PRIMARY KEY,
            probability numeric NOT NULL,
            stock_return numeric NOT NULL,
            industry_return numeric NOT NULL,
            excess_return numeric GENERATED ALWAYS AS (stock_return - industry_return) STORED,
            outcome integer GENERATED ALWAYS AS
                (CASE WHEN stock_return > industry_return THEN 1 ELSE 0 END) STORED,
            brier_error numeric GENERATED ALWAYS AS
                (power(probability - CASE WHEN stock_return > industry_return THEN 1 ELSE 0 END, 2))
                STORED,
            settled_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            FOREIGN KEY (ledger_id, probability) REFERENCES prediction_signal_ledger(id, probability)
        )
    """)


def set_permissions():
    op.execute("""
        CREATE FUNCTION public.deny_history_change() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION '历史记录只允许新增';
        END; $$
    """)
    for table in ("pit_buyback_events", "prediction_signal_ledger", "prediction_settlements"):
        op.execute(f"""
            CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE OR TRUNCATE ON {table}
            FOR EACH STATEMENT EXECUTE FUNCTION public.deny_history_change()
        """)
        op.execute(f"REVOKE UPDATE, DELETE, TRUNCATE ON {table} FROM PUBLIC, fw_app, ro_analyst")
    for trigger_function in ("assign_buyback_revision", "seal_signal", "deny_history_change"):
        op.execute(f"REVOKE ALL ON FUNCTION public.{trigger_function}() FROM PUBLIC")
    op.execute("REVOKE ALL ON FUNCTION public.fn_get_buyback_as_of(timestamptz) FROM PUBLIC")
    op.execute("""
        GRANT EXECUTE ON FUNCTION public.fn_get_buyback_as_of(timestamptz) TO fw_app, ro_analyst
    """)
    op.execute("GRANT SELECT ON raw_announcements, staff_roles TO ro_analyst, fw_app")
    op.execute("""
        GRANT SELECT ON pit_daily_market, prediction_signal_ledger, prediction_settlements TO ro_analyst
    """)
    op.execute("""
        GRANT INSERT, UPDATE(local_path, sha256, reconciliation_status) ON raw_announcements TO fw_app
    """)
    op.execute("""
        GRANT INSERT (announcement_id, security_code, first_plan_date, stage, purpose, funding_source,
                      amount_lower, amount_upper, price_cap, repurchased_amount, prompt_version,
                      model, evidence, available_at), SELECT(id) ON pit_buyback_events TO fw_app
    """)
    op.execute("""
        GRANT INSERT (event_id, registered_at, target, horizon_days, probability, model_version)
        ON prediction_signal_ledger TO fw_app
    """)
    op.execute("""
        GRANT INSERT (ledger_id, probability, stock_return, industry_return, settled_at)
        ON prediction_settlements TO fw_app
    """)


def downgrade():
    # 登录角色和扩展可能被其他项目复用，回退只清理本修订的对象。
    op.execute("DROP TABLE prediction_settlements, prediction_signal_ledger")
    op.execute("DROP FUNCTION public.seal_signal()")
    op.execute("DROP TABLE pit_daily_market")
    op.execute("DROP FUNCTION public.fn_get_buyback_as_of(timestamptz)")
    op.execute("DROP TABLE pit_buyback_events")
    op.execute("DROP FUNCTION public.assign_buyback_revision(), public.deny_history_change()")
    op.execute("DROP TABLE kb_document_chunks, raw_announcements, app_users, staff_roles")
