"""评测各模块共用的小件。"""

from contextlib import contextmanager

from backend.common import db


@contextmanager
def connection(conn=None):
    """给了连接就用它（调用方管事务），没给就自己开一条，正常结束时提交。"""
    if conn is not None:
        yield conn
    else:
        with db.connect() as own:
            yield own


def squeeze(text):
    """去掉全部空白。原件文字的空格和换行是版面带来的，找原句、比值时都先去掉。"""
    return "".join(str(text).split())


def percentile(values, fraction):
    """线性插值的分位数，和数据库的 percentile_cont 一个算法。空列表返回 None。"""
    values = sorted(value for value in values if value is not None)
    if not values:
        return None
    position = (len(values) - 1) * fraction
    low = int(position)
    high = min(low + 1, len(values) - 1)
    return values[low] + (values[high] - values[low]) * (position - low)
