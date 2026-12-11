"""评测与选型：批量运行器、金标、银标、打分、四种自动核查、错例分类、前后对比、选型。

别的工作流常用的两样：
    from backend.evals import is_gold, gold_ids      # 金标不进提示词示例、不进训练数据
    from backend.evals import runner                 # 批量抽取，见 runner.py
"""

from backend.common import db

GOLD_IDS = "SELECT announcement_id FROM eval_set_items WHERE set_name = 'gold' ORDER BY ordinal"


def gold_ids(conn=None):
    """金标那 20 份的公告编号。选提示词示例、攒训练数据之前先把它们剔掉。"""
    if conn is not None:
        return [row["announcement_id"] for row in conn.execute(GOLD_IDS)]
    with db.connect() as own:
        return [row["announcement_id"] for row in own.execute(GOLD_IDS)]


def is_gold(announcement_id, conn=None):
    """这份公告是不是金标。SQL 里可以直接用 eval_is_gold(公告编号)。"""
    query = "SELECT eval_is_gold(%s) AS gold"
    if conn is not None:
        return conn.execute(query, (announcement_id,)).fetchone()["gold"]
    with db.connect() as own:
        return own.execute(query, (announcement_id,)).fetchone()["gold"]
