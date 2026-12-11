"""抽样：按标题分层随机抽金标，按随机序排出银标的候选池。

总体是已经归档了原件的回购公告（原件是后台按随机顺序下载的）。只抽挂网时间早于
截止日的，之后的公告留着当"模型没见过的新数据"。随机靠一个种子：排序键是
md5(公告编号 + 种子)，同一个种子抽出来的一模一样。
"""

from datetime import date

from psycopg.types.json import Jsonb

from backend.common import db

from . import strata

DEFAULT_SEED = 20261211
DEFAULT_BEFORE = date(2026, 7, 1)
GOLD = "gold"
POOL = "silver-pool"
ELIGIBLE = """topic = 'share_buyback' AND sha256 IS NOT NULL AND NOT code_needs_review
              AND (announced_at AT TIME ZONE 'Asia/Shanghai')::date < %(before)s"""


def coverage(before=DEFAULT_BEFORE, conn=None):
    """各层的份数：全部回购公告、已有原件的、能进考题的（有原件且早于截止日）。"""
    query = f"""
        SELECT {strata.sql_case()} AS stratum, count(*) AS total, count(sha256) AS with_original,
               count(*) FILTER (WHERE {ELIGIBLE}) AS eligible
        FROM raw_announcements WHERE topic = 'share_buyback' GROUP BY 1
    """
    def read(c):
        return {row["stratum"]: row for row in c.execute(query, {"before": before})}

    if conn is not None:
        rows = read(conn)
    else:
        with db.connect() as own:
            rows = read(own)
    items = [{"stratum": code, "label": strata.LABELS[code], "total": 0, "with_original": 0,
              "eligible": 0, **(rows.get(code) or {})} for code in strata.ORDER]
    total = sum(item["total"] for item in items)
    named = sum(item["total"] for item in items if item["stratum"] != strata.OTHER)
    return {"items": items, "total": total, "named": named, "named_share": named / total if total else None,
            "before": before.isoformat()}


def _set(conn, name):
    return conn.execute("SELECT * FROM eval_sets WHERE name = %s", (name,)).fetchone()


def set_items(name, conn=None):
    query = """
        SELECT i.announcement_id, i.stratum, i.ordinal, a.title, a.security_code, a.security_name,
               a.announced_at
        FROM eval_set_items i JOIN raw_announcements a USING (announcement_id)
        WHERE i.set_name = %s ORDER BY i.ordinal
    """
    if conn is not None:
        return conn.execute(query, (name,)).fetchall()
    with db.connect() as own:
        return own.execute(query, (name,)).fetchall()


def draw_gold(*, seed=DEFAULT_SEED, quota=None, before=DEFAULT_BEFORE, conn=None):
    """分层随机抽金标。已经抽过就原样返回，不重抽（金标定了就不动）。

    返回 {created, items, shortfall}；shortfall 是哪几层的原件不够配额、各缺几份。
    """
    quota = quota or strata.GOLD_QUOTA

    def draw(c):
        if _set(c, GOLD):
            return {"created": False, "items": set_items(GOLD, c), "shortfall": {}}
        picked, shortfall = [], {}
        for code in strata.ORDER:
            want = quota.get(code, 0)
            if not want:
                continue
            rows = c.execute(f"""
                SELECT announcement_id FROM raw_announcements
                WHERE {ELIGIBLE} AND {strata.sql_case()} = %(stratum)s
                ORDER BY md5(announcement_id || %(seed)s::text) LIMIT %(want)s
            """, {"before": before, "stratum": code, "seed": seed, "want": want}).fetchall()
            if len(rows) < want:
                shortfall[code] = want - len(rows)
            picked += [(row["announcement_id"], code) for row in rows]
        c.execute("INSERT INTO eval_sets (name, kind, seed, params) VALUES (%s, 'gold', %s, %s)",
                  (GOLD, seed, Jsonb({"quota": quota, "before": before.isoformat(),
                                      "shortfall": shortfall})))
        with c.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO eval_set_items (set_name, announcement_id, stratum, ordinal) VALUES (%s, %s, %s, %s)",
                [(GOLD, announcement_id, code, index) for index, (announcement_id, code) in enumerate(picked)])
        return {"created": True, "items": set_items(GOLD, c), "shortfall": shortfall}

    if conn is not None:
        return draw(conn)
    with db.connect() as own:
        return draw(own)


def draw_pool(*, size=2000, seed=DEFAULT_SEED, before=DEFAULT_BEFORE, include_other=False, conn=None):
    """排出银标的候选池：能进考题的公告去掉金标，按随机序取前 size 份。已经排过就原样返回。

    缺省不含"其他"层（持股情况、调价这些公告里没有要抽的字段），各层按实有比例随机。
    """
    def draw(c):
        existing = _set(c, POOL)
        if existing:
            return {"created": False, "size": c.execute(
                "SELECT count(*) AS n FROM eval_set_items WHERE set_name = %s", (POOL,)).fetchone()["n"]}
        c.execute("INSERT INTO eval_sets (name, kind, seed, params) VALUES (%s, 'pool', %s, %s)",
                  (POOL, seed, Jsonb({"before": before.isoformat(), "include_other": include_other})))
        inserted = c.execute(f"""
            INSERT INTO eval_set_items (set_name, announcement_id, stratum, ordinal)
            SELECT %(pool)s, announcement_id, stratum, row_number() OVER (ORDER BY key) - 1
            FROM (
                SELECT announcement_id, {strata.sql_case()} AS stratum,
                       md5(announcement_id || %(seed)s::text) AS key
                FROM raw_announcements
                WHERE {ELIGIBLE} AND NOT eval_is_gold(announcement_id)
            ) candidates
            WHERE %(include_other)s OR stratum <> '{strata.OTHER}'
            ORDER BY key LIMIT %(size)s
        """, {"pool": POOL, "seed": seed, "before": before, "size": size,
              "include_other": include_other}).rowcount
        return {"created": True, "size": inserted}

    if conn is not None:
        return draw(conn)
    with db.connect() as own:
        return draw(own)


def sampling_note(conn=None):
    """抽样说明要填的数：种子、时间窗、各层的金标份数和银标候选份数。"""
    query = """
        SELECT s.name, s.seed, s.params, i.stratum, count(i.announcement_id) AS n
        FROM eval_sets s LEFT JOIN eval_set_items i ON i.set_name = s.name
        WHERE s.name IN (%s, %s) GROUP BY s.name, s.seed, s.params, i.stratum
    """
    if conn is not None:
        rows = conn.execute(query, (GOLD, POOL)).fetchall()
    else:
        with db.connect() as own:
            rows = own.execute(query, (GOLD, POOL)).fetchall()
    note = {"seed": None, "before": None, "gold": {}, "pool": {}, "shortfall": {}}
    for row in rows:
        side = "gold" if row["name"] == GOLD else "pool"
        if row["stratum"]:
            note[side][row["stratum"]] = row["n"]
        if side == "gold":
            note["seed"], note["before"] = row["seed"], row["params"].get("before")
            note["shortfall"] = row["params"].get("shortfall") or {}
    return note
