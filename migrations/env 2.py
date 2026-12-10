import os

from alembic import context
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

# 运行身份和连接串由启动方提供，迁移专用账号不交给后端服务。
database_url = os.environ["MIGRATION_DATABASE_URL"]
if context.is_offline_mode():
    context.configure(url=database_url, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    engine = create_engine(database_url, poolclass=NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection)
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()
