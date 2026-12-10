"""数据库连接的统一入口：应用账号、只读分析账号，以及带岗位和回放时点的会话。"""

import os
from contextlib import contextmanager
from datetime import datetime

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

# 与迁移 0001 预置的 staff_roles.code 一致。
ROLES = ("research", "investment_banking", "compliance", "product")
DEFAULT_ROLE = "research"
IDENTITIES = {"app": "DATABASE_URL", "analyst": "ANALYST_DATABASE_URL"}


def connect(identity="app", *, autocommit=False, timeout=5):
    """返回一条连接，行以字典形式给出。identity 取 app（应用账号）或 analyst（只读账号）。

    用 with 包住：正常结束提交，出异常回滚，退出时关闭。
    """
    try:
        variable = IDENTITIES[identity]
    except KeyError:
        raise ValueError("identity 只能是 app 或 analyst") from None
    return psycopg.connect(
        os.environ[variable], row_factory=dict_row, connect_timeout=timeout, autocommit=autocommit
    )


def apply_context(conn, *, role=None, as_of=None, trace_id=None, identity="app"):
    """把岗位、回放时点、追踪编号写进当前事务的会话变量，事务结束自动失效。

    数据库里用 app_role()、app_as_of()、app_is_replay() 读取。as_of 为 None 表示现在。
    """
    if role is not None and role not in ROLES:
        raise ValueError(f"未知岗位 {role}")
    if as_of is not None and (not isinstance(as_of, datetime) or as_of.utcoffset() is None):
        raise ValueError("回放时点必须是带时区的时刻")
    settings = {
        "app.role": role or "",
        "app.as_of": as_of.isoformat() if as_of else "",
        "app.trace_id": trace_id or "",
    }
    for name, value in settings.items():
        if identity == "analyst":
            # 只读账号被收回了 set_config（防模型写的查询自己改岗位），改用 SET LOCAL。
            conn.execute(
                sql.SQL("SET LOCAL {} = {}").format(sql.Identifier(*name.split(".")), sql.Literal(value))
            )
        else:
            conn.execute("SELECT set_config(%s, %s, true)", (name, value))


@contextmanager
def session(ctx=None, *, role=None, as_of=None, trace_id=None, identity="app"):
    """开一条带岗位和回放时点的连接，整个 with 块是一个事务。

    ctx 是 backend.common.context.RequestContext；也可以直接给 role、as_of。
    块内不要手动 commit，否则会话变量随事务结束而失效。
    """
    if ctx is not None:
        role = role or ctx.role
        as_of = as_of or ctx.as_of
        trace_id = trace_id or ctx.trace_id
    with connect(identity) as conn:
        apply_context(conn, role=role or DEFAULT_ROLE, as_of=as_of, trace_id=trace_id, identity=identity)
        yield conn
