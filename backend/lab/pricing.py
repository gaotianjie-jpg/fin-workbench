"""成本测算用的单价表和汇率。缺省值在这里，网页上改了就存进 cost_settings，最新一行生效。"""

from psycopg.types.json import Jsonb

from backend.common import db

# 百炼官网北京地域的标价，人民币，每百万 token。取价日期见 priced_on，网页上可改。
# 汇率是示例值，上课当天按实际汇率改。
DEFAULTS = {
    "currency": "CNY",
    "priced_on": "2026-12-10",
    "source": "阿里云百炼官网，北京地域标价，不计限时折扣和批量半价",
    "usd_cny": 7.1,
    # 输入里命中缓存的部分按输入价的几成算。网关自带的单价表对这几款都是两成。
    "cache_rate": 0.2,
    "models": [
        {"model": "qwen3.7-plus", "routes": ["buyback", "qwen-plus"], "input": 2, "output": 8,
         "note": "输入超过 25.6 万 token 的那一档是 6 和 24；批量调用半价"},
        {"model": "qwen3.8-max", "routes": ["qwen-max"], "input": 12, "output": 36,
         "note": "批量调用半价"},
        {"model": "qwen3.8-flash", "routes": ["qwen-flash"], "input": 0.8, "output": 2.7,
         "note": "思考和不思考同价"},
        {"model": "deepseek-v4-pro", "routes": ["buyback-deepseek", "deepseek-pro"],
         "input": 12, "output": 24, "note": ""},
        {"model": "deepseek-v4.1-flash", "routes": ["deepseek-flash"], "input": 2, "output": 8,
         "note": "忙时价；闲时（北京时间 22:00 到次日 08:00）是 1 和 4"},
    ],
    "volumes": [
        {"label": "全市场全读", "count": 720000, "note": "2025 年全市场 71.9 万份公告"},
        {"label": "只读标题带回购的", "count": 27000, "note": "一年约 1.6 万到 2.7 万份，取上限"},
    ],
}


class BadSettings(ValueError):
    pass


def validate(settings):
    """只收认识的几项，数字必须是正数。返回整理好的一份。"""
    try:
        rate = float(settings["usd_cny"])
        cache_rate = float(settings.get("cache_rate", DEFAULTS["cache_rate"]))
        models = [{
            "model": str(item["model"]).strip()[:80],
            "routes": [str(route).strip()[:80] for route in item.get("routes") or []],
            "input": float(item["input"]), "output": float(item["output"]),
            "note": str(item.get("note") or "")[:200],
        } for item in settings["models"]]
        volumes = [{"label": str(item["label"]).strip()[:40], "count": int(item["count"]),
                    "note": str(item.get("note") or "")[:200]} for item in settings["volumes"]]
    except (KeyError, TypeError, ValueError) as exc:
        raise BadSettings("单价表填得不完整：每款模型要有名字、输入价和输出价，汇率和份数要是数字") from exc
    if not 1 <= rate <= 20:
        raise BadSettings("汇率要在 1 到 20 之间（1 美元合多少人民币）")
    if not 0 <= cache_rate <= 1:
        raise BadSettings("缓存折扣要在 0 到 1 之间（0.2 表示按输入价的两成算）")
    if not models or any(not m["model"] or m["input"] < 0 or m["output"] < 0 for m in models):
        raise BadSettings("单价不能是负数，模型名不能为空")
    if any(not v["label"] or v["count"] <= 0 for v in volumes):
        raise BadSettings("一年的份数要大于 0")
    return {
        "currency": "CNY", "priced_on": str(settings.get("priced_on") or "")[:20],
        "source": str(settings.get("source") or "")[:200], "usd_cny": rate,
        "cache_rate": cache_rate, "models": models, "volumes": volumes,
    }


def current(conn=None):
    def read(c):
        return c.execute("SELECT settings, created_at FROM cost_settings ORDER BY id DESC LIMIT 1").fetchone()

    if conn is not None:
        row = read(conn)
    else:
        with db.connect() as own:
            row = read(own)
    if row is None:
        return {**DEFAULTS, "saved_at": None}
    return {**DEFAULTS, **row["settings"], "saved_at": row["created_at"]}


def save(settings, *, role="research", conn=None):
    cleaned = validate(settings)

    def write(c):
        c.execute("INSERT INTO cost_settings (settings, role_code) VALUES (%s, %s)", (Jsonb(cleaned), role))

    if conn is not None:
        write(conn)
    else:
        with db.connect() as own:
            write(own)
    return cleaned
