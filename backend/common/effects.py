"""效果指标：每课"效果怎么量"里的数都登记到 effect_metrics（只增），首页漏斗从这里读。"""

from decimal import Context, Decimal

from . import db

# 建议的环节名和它们在全链路里的先后；表里不限死，新环节用小写字母、数字、下划线。
STAGES = ("parse", "extract", "retrieve", "qa", "agent", "adoption", "predict")

INSERT = """
    INSERT INTO effect_metrics (stage, metric, value, unit, version, lesson, sample_size, note)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id
"""
READ = """
    SELECT id, stage, metric, value, unit, version, lesson, sample_size, note, recorded_at
    FROM effect_metrics
    WHERE (%(stage)s::text IS NULL OR stage = %(stage)s)
      AND (%(lesson)s::int IS NULL OR lesson = %(lesson)s)
    ORDER BY stage, metric, id DESC
"""


def _valid_value(number):
    # 最多 18 位整数、12 位有效小数。多写的尾零不影响精度。
    if not number.is_finite() or number.copy_abs() >= 10**18:
        return False
    _, digits, exponent = number.as_tuple()
    excess = -exponent - 12
    return excess <= 0 or not any(digits[-excess:])


def record(stage, metric, value, *, unit="", version="", lesson=None, sample_size=None, note=None,
           conn=None):
    """登记一个效果数字，返回行号。同一指标重复登记不覆盖，最新一行就是当前值。

    stage 环节，如 extract；metric 指标名，如 "字段 F1"；unit 单位，如 "%"、"美元/份"、"毫秒"；
    version 是被量的那个版本（提示词版本、模型路由等）；lesson 是第几课。
    """
    if isinstance(value, bool) or not isinstance(value, int | float | Decimal):
        raise TypeError("value 必须是数字")
    number = Decimal(str(value)) if isinstance(value, float) else Decimal(value)
    if not _valid_value(number):
        raise ValueError("value 必须有限，绝对值小于 10^18，最多 12 位小数")
    # 数值已经验证，最多 30 位有效数字。去掉多余的尾零，避免超出 PostgreSQL 的 scale。
    stored = number.normalize(Context(prec=30)) if number else Decimal(0)
    row = (stage, metric, stored, unit, version, lesson, sample_size, note)
    if conn is not None:
        return conn.execute(INSERT, row).fetchone()["id"]
    with db.connect() as own:
        return own.execute(INSERT, row).fetchone()["id"]


def read(*, stage=None, lesson=None, history=20, conn=None):
    """每个（环节，指标）一项：latest 是最新值，history 是从新到旧的历次登记。"""
    values = {"stage": stage, "lesson": lesson}
    if conn is not None:
        rows = conn.execute(READ, values).fetchall()
    else:
        with db.connect() as own:
            rows = own.execute(READ, values).fetchall()
    items = {}
    for row in rows:
        key = (row["stage"], row["metric"])
        point = {k: row[k] for k in ("id", "value", "unit", "version", "lesson", "sample_size",
                                     "note", "recorded_at")}
        if isinstance(point["value"], Decimal) and not _valid_value(point["value"]):
            # 保留历史行，无法表示的旧指标和非有限值按无效值展示。
            point["value"], point["invalid"] = None, True
        if key not in items:
            items[key] = {"stage": row["stage"], "metric": row["metric"], "unit": row["unit"],
                          "latest": point, "history": []}
        if len(items[key]["history"]) < history:
            items[key]["history"].append(point)
    order = {name: index for index, name in enumerate(STAGES)}
    return sorted(items.values(), key=lambda item: (order.get(item["stage"], len(order)),
                                                    item["stage"], item["metric"]))
