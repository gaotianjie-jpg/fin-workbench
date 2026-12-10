"""记录目录查询所属板块，逐日逐板块追加采集核对结果。"""

from alembic import op

revision = "0004_catalog_scan_audit"
down_revision = "0003_pending_security_codes"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE public.raw_announcements ADD COLUMN catalog_plate text
            CHECK (catalog_plate IN ('sh', 'sz', 'bj'))
    """)
    op.execute("GRANT UPDATE(catalog_plate) ON public.raw_announcements TO fw_app")
    op.execute("""
        CREATE TABLE public.catalog_scan_audits (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            catalog_date date NOT NULL,
            plate text NOT NULL CHECK (plate IN ('sh', 'sz', 'bj')),
            expected_count integer NOT NULL CHECK (expected_count >= 0),
            actual_count integer NOT NULL CHECK (actual_count >= 0),
            difference integer GENERATED ALWAYS AS (expected_count - actual_count) STORED NOT NULL,
            fetched_at timestamptz NOT NULL DEFAULT transaction_timestamp()
        )
    """)
    op.execute("""
        CREATE INDEX catalog_scan_audits_day_plate ON public.catalog_scan_audits
            (catalog_date, plate, id DESC)
    """)
    op.execute("GRANT SELECT ON public.catalog_scan_audits TO fw_app, ro_analyst")
    op.execute("""
        GRANT INSERT(catalog_date, plate, expected_count, actual_count)
        ON public.catalog_scan_audits TO fw_app
    """)


def downgrade():
    op.execute("DROP TABLE public.catalog_scan_audits")
    op.execute("ALTER TABLE public.raw_announcements DROP COLUMN catalog_plate")
