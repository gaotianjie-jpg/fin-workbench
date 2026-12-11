"""告警键约束保留存量，只检查新写入的行。"""

from alembic import op

revision = "0008_common_fix2"
down_revision = "0007_common_fix"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE public.alerts DROP CONSTRAINT alerts_dedup_key_not_blank")
    op.execute("""
        ALTER TABLE public.alerts ADD CONSTRAINT alerts_dedup_key_not_blank
            CHECK (dedup_key ~ '[^[:space:]]') NOT VALID
    """)


def downgrade():
    op.execute("ALTER TABLE public.alerts DROP CONSTRAINT alerts_dedup_key_not_blank")
    op.execute("""
        ALTER TABLE public.alerts ADD CONSTRAINT alerts_dedup_key_not_blank
            CHECK (btrim(dedup_key) <> '')
    """)
