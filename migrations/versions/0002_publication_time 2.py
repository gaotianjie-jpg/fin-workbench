"""区分上海零点的日期型公告，并允许按交易日历重算目录。"""

from alembic import op

from backend.catalog.recompute import recompute
from backend.catalog.rules import TradingCalendar

revision = "0002_publication_time"
down_revision = "0001_workbench"
branch_labels = None
depends_on = None


def set_event_readers(*, current: bool):
    # 表中保留追加时的值，唯一时点入口按当前目录过滤，也对外返回同一个时间。
    clock = "a.available_at" if current else "e.available_at"
    op.execute(f"""
        CREATE OR REPLACE FUNCTION public.fn_get_buyback_as_of(cutoff timestamptz)
        RETURNS SETOF public.pit_buyback_events
        LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
            SELECT DISTINCT ON (
                e.security_code, e.first_plan_date,
                CASE WHEN e.first_plan_date IS NULL THEN e.announcement_id END
            ) e.id, e.announcement_id, e.security_code, e.first_plan_date, e.revision,
              e.stage, e.purpose, e.funding_source, e.amount_lower, e.amount_upper,
              e.price_cap, e.repurchased_amount, e.prompt_version, e.model, e.evidence, {clock}
            FROM public.pit_buyback_events e JOIN public.raw_announcements a USING (announcement_id)
            WHERE {clock} <= cutoff
            ORDER BY e.security_code, e.first_plan_date,
                CASE WHEN e.first_plan_date IS NULL THEN e.announcement_id END,
                {clock} DESC, a.announced_at DESC, e.revision DESC, e.id DESC
        $$
    """)
    if current:
        event_clock = """
            SELECT a.available_at FROM public.pit_buyback_events e
            JOIN public.raw_announcements a USING (announcement_id)
            WHERE e.id = NEW.event_id FOR SHARE OF a
        """
    else:
        event_clock = "SELECT available_at FROM public.pit_buyback_events WHERE id = NEW.event_id"
    # 登记与重算对同一公告加相容的读锁或排他写锁，封链内容沿用第一版字节格式。
    op.execute(f"""
        CREATE OR REPLACE FUNCTION public.seal_signal() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        DECLARE
            last_id bigint;
            last_hash text;
            body text;
        BEGIN
            IF NEW.registered_at <= ({event_clock}) THEN
                RAISE EXCEPTION '登记时间必须晚于事件可用时间';
            END IF;
            PERFORM pg_advisory_xact_lock(74691, 1);
            SELECT id, row_hash INTO last_id, last_hash
            FROM public.prediction_signal_ledger ORDER BY id DESC LIMIT 1;
            NEW.id := coalesce(last_id, 0) + 1;
            NEW.previous_hash := coalesce(last_hash, repeat('0', 64));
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


def upgrade():
    # 第一版的三列外键含可用时间，会禁止目录校正。按引用关系识别数据库生成的约束名。
    op.execute("""
        DO $$
        DECLARE fk name;
        BEGIN
            SELECT conname INTO STRICT fk FROM pg_constraint
            WHERE conrelid = 'public.pit_buyback_events'::regclass AND contype = 'f'
              AND confrelid = 'public.raw_announcements'::regclass AND cardinality(conkey) = 3;
            EXECUTE format('ALTER TABLE public.pit_buyback_events DROP CONSTRAINT %I', fk);
        END; $$
    """)
    op.execute("""
        ALTER TABLE raw_announcements
            ADD CONSTRAINT raw_announcement_security UNIQUE (announcement_id, security_code),
            ADD COLUMN announcement_time_known boolean GENERATED ALWAYS AS
                ((announced_at AT TIME ZONE 'Asia/Shanghai')::time <> time '00:00:00') STORED NOT NULL
    """)
    op.execute("""
        ALTER TABLE pit_buyback_events ADD CONSTRAINT pit_buyback_source
        FOREIGN KEY (announcement_id, security_code) REFERENCES raw_announcements(announcement_id, security_code)
    """)
    op.execute("""
        CREATE FUNCTION public.snapshot_buyback_time() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        BEGIN
            SELECT available_at INTO STRICT NEW.available_at
            FROM public.raw_announcements WHERE announcement_id = NEW.announcement_id FOR SHARE;
            RETURN NEW;
        END; $$
    """)
    op.execute("""
        CREATE TRIGGER snapshot_source_time BEFORE INSERT ON pit_buyback_events
        FOR EACH ROW EXECUTE FUNCTION public.snapshot_buyback_time()
    """)
    op.execute("REVOKE ALL ON FUNCTION public.snapshot_buyback_time() FROM PUBLIC")
    op.execute("GRANT UPDATE (available_at) ON raw_announcements TO fw_app")
    set_event_readers(current=True)

    if op.get_context().as_sql:
        # 静态 SQL 无法用 Python 日历读取和重算存量。允许空库，非空库阻止提交迁移。
        op.execute("""
            DO $$ BEGIN
                IF EXISTS (SELECT FROM raw_announcements) THEN
                    RAISE EXCEPTION '已有公告，请使用 alembic upgrade head 连接该库以重算存量';
                END IF;
            END; $$
        """)
    else:
        conn = op.get_bind().connection.driver_connection
        scanned, changed = recompute(conn, TradingCalendar.load())
        op.get_context().config.print_stdout("公告可用时间迁移，扫描 %d 行，变更 %d 行。", scanned, changed)
    op.execute("""
        ALTER TABLE raw_announcements ADD CONSTRAINT unknown_time_after_close CHECK (
            announcement_time_known OR available_at >
              (((announced_at AT TIME ZONE 'Asia/Shanghai')::date + time '15:00') AT TIME ZONE 'Asia/Shanghai')
        )
    """)


def downgrade():
    # 目录若已与历史事件快照有别，恢复旧外键会明确报错，整个回退事务撤销。
    op.execute("""
        ALTER TABLE pit_buyback_events ADD FOREIGN KEY (announcement_id, security_code, available_at)
            REFERENCES raw_announcements(announcement_id, security_code, available_at)
    """)
    set_event_readers(current=False)
    op.execute("DROP TRIGGER snapshot_source_time ON pit_buyback_events")
    op.execute("DROP FUNCTION public.snapshot_buyback_time()")
    op.execute("REVOKE UPDATE (available_at) ON raw_announcements FROM fw_app")
    op.execute("ALTER TABLE pit_buyback_events DROP CONSTRAINT pit_buyback_source")
    op.execute("""
        ALTER TABLE raw_announcements DROP CONSTRAINT raw_announcement_security,
            DROP CONSTRAINT unknown_time_after_close, DROP COLUMN announcement_time_known
    """)
