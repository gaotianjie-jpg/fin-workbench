"""只看公告标题就能知道的东西：这份公告处在回购的哪一步、算不算一轮回购的开头。

全量抽取还没跑的时候，6 万份公告只有标题和行情可用，历史回放就靠这里的规则。
"""

import re
from datetime import timedelta

# 先排除两类标题带"回购"却不是股份回购的公告，再按从具体到一般的顺序判阶段。
RULES = (
    ("pledge", re.compile(r"质押式回购|约定购回|回购交易|逆回购|回购义务|回购担保")),
    ("restricted", re.compile(r"限制性股票|激励对象|股权激励.*回购")),
    ("result", re.compile(r"实施结果|回购结果|回购完成|完成回购|实施完毕|实施完成|期限届满|届满")),
    ("first", re.compile(r"首次回购|首次实施回购|首次以")),
    ("progress", re.compile(r"进展|比例达到|达到\s*[0-9]+\s*%|增加\s*[0-9]+\s*%")),
    ("holders", re.compile(r"前十大|前十名|前 10 名|前10名")),
    ("adjust", re.compile(r"调整.*(价格|上限|方案|用途|资金)|变更.*(用途|方案)")),
    ("terminate", re.compile(r"终止")),
    ("cancel", re.compile(r"注销|通知债权人|减少注册资本")),
    ("report", re.compile(r"回购报告书")),
    ("proposal", re.compile(r"提议")),
    ("plan", re.compile(r"预案|方案|回购公司股份的公告|回购股份的公告|回购部分社会公众股")),
)
STAGE_NAMES = {
    "pledge": "质押式回购等（不是股份回购）", "restricted": "限制性股票回购注销（股权激励）",
    "result": "实施结果或完成", "first": "首次回购", "progress": "进展", "holders": "前十大股东名单",
    "adjust": "调整方案或价格上限", "terminate": "终止", "cancel": "注销或通知债权人",
    "report": "回购报告书", "proposal": "提议回购", "plan": "预案或方案", "other": "其他",
}
NOT_BUYBACK = frozenset({"pledge", "restricted"})
PLAN_STAGES = frozenset({"proposal", "plan"})
# 一轮回购的开头：预案类标题，且同一证券此前 180 个自然日内没有别的预案类公告。
ROUND_GAP = timedelta(days=180)
POOLS = {"first_plan": "每轮回购只取首次预案", "all": "每份回购公告都算"}


def stage_of(title):
    for stage, pattern in RULES:
        if pattern.search(title or ""):
            return stage
    return "other"


def mark_round_starts(items):
    """items 是带 security_code、available_at、announcement_id、title 的字典列表。

    返回属于"一轮回购开头"的公告编号集合。只往回看，不用到任何一条晚于它的公告。
    """
    starts, last_plan = set(), {}
    ordered = sorted(items, key=lambda item: (item["available_at"], item["announcement_id"]))
    for item in ordered:
        if stage_of(item["title"]) not in PLAN_STAGES:
            continue
        code, moment = item["security_code"], item["available_at"]
        previous = last_plan.get(code)
        if previous is None or moment - previous > ROUND_GAP:
            starts.add(item["announcement_id"])
        last_plan[code] = moment
    return starts


def in_pool(pool, stage, is_round_start):
    if pool == "first_plan":
        return is_round_start
    if pool == "all":
        return stage not in NOT_BUYBACK
    raise ValueError(f"未知样本口径 {pool}")
