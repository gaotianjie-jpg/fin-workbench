"""零点公告的可用时间：沪深改记当日开盘前，约束相应放宽。

来源把"只有日期、没有时刻"的公告记成上海零点。原约束要求这类公告的可用时间晚于
挂网日 15:00；实测沪深的零点公告当日凌晨已挂网，规则改为当日 09:15，约束改成
"晚于挂网时间戳本身"。北交所仍顺延到下一交易日，由程序规则决定。
"""

from alembic import op

revision = "0005_midnight_rule"
down_revision = "0004_catalog_scan_audit"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE raw_announcements DROP CONSTRAINT unknown_time_after_close")
    op.execute("""
        ALTER TABLE raw_announcements ADD CONSTRAINT unknown_time_after_midnight CHECK (
            announcement_time_known OR available_at > announced_at
        )
    """)


def downgrade():
    # 已按新规则重算的行不满足旧约束，回退时只约束之后写入的行。
    op.execute("ALTER TABLE raw_announcements DROP CONSTRAINT unknown_time_after_midnight")
    op.execute("""
        ALTER TABLE raw_announcements ADD CONSTRAINT unknown_time_after_close CHECK (
            announcement_time_known OR available_at >
              (((announced_at AT TIME ZONE 'Asia/Shanghai')::date + time '15:00') AT TIME ZONE 'Asia/Shanghai')
        ) NOT VALID
    """)
