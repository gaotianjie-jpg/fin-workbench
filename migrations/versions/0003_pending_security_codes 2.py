"""保留尚未确认交易所的来源代码，按公告编号维护待核实清单。"""

from alembic import op

revision = "0003_pending_security_codes"
down_revision = "0002_publication_time"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE public.raw_announcements
            ALTER COLUMN exchange DROP NOT NULL,
            DROP CONSTRAINT raw_announcements_security_code_check,
            ADD CONSTRAINT raw_code_matches_exchange CHECK (
                CASE WHEN exchange IS NULL THEN btrim(security_code) <> ''
                     ELSE security_code ~ '^[0-9]{6}[.](SH|SZ|BJ)$' END
            ),
            ADD COLUMN code_needs_review boolean GENERATED ALWAYS AS (exchange IS NULL) STORED NOT NULL
    """)
    op.execute("""
        CREATE TABLE public.pending_security_codes (
            announcement_id text PRIMARY KEY REFERENCES public.raw_announcements ON DELETE CASCADE,
            security_code text NOT NULL
        )
    """)
    # 之前所有公告都有非空交易所。以后清单与目录在同一事务中更新。
    op.execute("""
        CREATE FUNCTION public.sync_pending_security_code() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        BEGIN
            IF NEW.exchange IS NULL THEN
                INSERT INTO public.pending_security_codes(announcement_id, security_code)
                VALUES (NEW.announcement_id, NEW.security_code)
                ON CONFLICT (announcement_id) DO UPDATE SET security_code = EXCLUDED.security_code;
            ELSE
                DELETE FROM public.pending_security_codes WHERE announcement_id = NEW.announcement_id;
            END IF;
            RETURN NULL;
        END; $$
    """)
    op.execute("""
        CREATE TRIGGER queue_unknown_security AFTER INSERT ON public.raw_announcements
        FOR EACH ROW WHEN (NEW.exchange IS NULL) EXECUTE FUNCTION public.sync_pending_security_code()
    """)
    op.execute("""
        CREATE TRIGGER refresh_unknown_security AFTER UPDATE OF exchange, security_code
        ON public.raw_announcements FOR EACH ROW WHEN (OLD.exchange IS NULL OR NEW.exchange IS NULL)
        EXECUTE FUNCTION public.sync_pending_security_code()
    """)
    op.execute("REVOKE ALL ON FUNCTION public.sync_pending_security_code() FROM PUBLIC")
    op.execute("GRANT SELECT ON public.pending_security_codes TO fw_app, ro_analyst")

    # 回购的分组和外键都依赖已确认的证券标识，判定时与可用时间共用同一个行锁。
    op.execute("""
        CREATE OR REPLACE FUNCTION public.snapshot_buyback_time() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        DECLARE needs_review boolean;
        BEGIN
            SELECT available_at, code_needs_review INTO STRICT NEW.available_at, needs_review
            FROM public.raw_announcements WHERE announcement_id = NEW.announcement_id FOR SHARE;
            IF needs_review THEN
                RAISE EXCEPTION '证券代码待核实，确认交易所后可写入回购事件';
            END IF;
            RETURN NEW;
        END; $$
    """)


def downgrade():
    # 仍有待核实代码时旧表无法表示，SET NOT NULL 将阻止降级并保留数据。
    op.execute("ALTER TABLE public.raw_announcements ALTER COLUMN exchange SET NOT NULL")
    op.execute("""
        CREATE OR REPLACE FUNCTION public.snapshot_buyback_time() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        BEGIN
            SELECT available_at INTO STRICT NEW.available_at
            FROM public.raw_announcements WHERE announcement_id = NEW.announcement_id FOR SHARE;
            RETURN NEW;
        END; $$
    """)
    op.execute("DROP TRIGGER queue_unknown_security ON public.raw_announcements")
    op.execute("DROP TRIGGER refresh_unknown_security ON public.raw_announcements")
    op.execute("DROP FUNCTION public.sync_pending_security_code()")
    op.execute("DROP TABLE public.pending_security_codes")
    op.execute("""
        ALTER TABLE public.raw_announcements
            DROP COLUMN code_needs_review, DROP CONSTRAINT raw_code_matches_exchange,
            ADD CONSTRAINT raw_announcements_security_code_check
                CHECK (security_code ~ '^[0-9]{6}[.](SH|SZ|BJ)$')
    """)
