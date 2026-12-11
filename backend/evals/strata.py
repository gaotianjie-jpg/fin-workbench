"""按标题关键词给回购公告分层。规则是写死的程序，不靠模型；从上到下第一条命中的算数。"""

import re

OTHER = "other"
# （层的代号，标题里的关键词）。顺序有讲究：
# 先把只是沾了"回购"两个字的公告（质押式回购、持股情况、通知债权人、中介意见等）归到"其他"；
# 限制性股票回购注销是另一件事，单独一层当干扰项；更正、终止比"进展""方案"更具体，排在前面；
# "回购报告书暨……进展"这类标题按报告书算。
RULES = (
    (OTHER, (r"质押|员工持股计划|出售|减持|子公司|法律意见|核查意见|审核意见|制度|前十大|前十名"
            r"|债权人|注销完成|拟注销|注销已回购|合同|专项贷款|贷款承诺|融资支持|提议|变更回购股份用途"
            r"|调整回购股份用途|调整.{0,12}价格|章程|协议")),
    ("restricted", r"限制性股票|股权激励|激励计划|激励对象|激励股份|业绩承诺|业绩补偿|补偿股份"),
    ("correction", r"更正|补充公告|补充说明|修订版|修订稿"),
    ("termination", r"终止"),
    ("completion", r"实施结果|实施完成|实施完毕|回购完成|回购结果|完成暨|期限届满|届满暨"),
    ("report", r"报告书|股东大会|股东会"),
    ("progress", r"进展|首次回购|首次实施|比例达到"),
    ("plan", r"方案|预案"),
)
LABELS = {
    "plan": "预案、方案", "report": "股东大会通过、回购报告书", "progress": "首次回购、进展",
    "completion": "完成", "termination": "终止", "correction": "更正、补充",
    "restricted": "限制性股票回购注销（干扰项）",
    OTHER: "其他（持股情况、调价、提议、通知债权人、中介意见等）",
}
ORDER = list(LABELS)
# 第 3 课建议的金标配额，共 20 份；"其他"层不进金标。
GOLD_QUOTA = {"plan": 4, "report": 2, "progress": 6, "completion": 3, "termination": 2,
              "correction": 2, "restricted": 1}
_COMPILED = [(code, re.compile(pattern)) for code, pattern in RULES]


def stratum(title):
    """返回这份公告归哪一层的代号。"""
    for code, pattern in _COMPILED:
        if pattern.search(title or ""):
            return code
    return OTHER


def sql_case(column="title"):
    """同一套规则的 SQL 写法，统计全库各层份数时用。和 stratum() 的一致性有测试盯着。"""
    whens = " ".join(f"WHEN {column} ~ '{pattern}' THEN '{code}'" for code, pattern in RULES)
    return f"CASE {whens} ELSE '{OTHER}' END"
