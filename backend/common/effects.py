"""效果指标：每课"效果怎么量"里的数都登记到 effect_metrics（只增），首页漏斗从这里读。"""

from decimal import Decimal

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


def record(stage, metric, value, *, unit="", version="", lesson=None, sample_size=None, note=None,
           conn=None):
    """登记一个效果数字，返回行号。同一指标重复登记不覆盖，最新一行就是当前值。

    stage 环节，如 extract；metric 指标名，如 "字段 F1"；unit 单位，如 "%"、"美元/份"、"毫秒"；
    version 是被量的那个版本（提示词版本、模型路由等）；lesson 是第几课。
    """
    if isinstance(value, bool) or not isinstance(value, int | float | Decimal):
        raise TypeError("value 必须是数字")
    if not Decimal(str(value)).is_finite():
        raise ValueError("value 不能是 NaN 或无穷大；量不出来就不要登记")
    row = (stage, metric, value, unit, version, lesson, sample_size, note)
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
        if isinstance(point["value"], Decimal) and not point["value"].is_finite():
            # 库里万一有 NaN、无穷大（迁移 0007 之前进来的），当作没有值，不让整个接口失败。
            point["value"], point["invalid"] = None, True
        if key not in items:
            items[key] = {"stage": row["stage"], "metric": row["metric"], "unit": row["unit"],
                          "latest": point, "history": []}
        if len(items[key]["history"]) < history:
            items[key]["history"].append(point)
    order = {name: index for index, name in enumerate(STAGES)}
    return sorted(items.values(), key=lambda item: (order.get(item["stage"], len(order)),
                                                    item["stage"], item["metric"]))
