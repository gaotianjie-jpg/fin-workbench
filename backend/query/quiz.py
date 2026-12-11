"""十个业务问题、独立的标准口径和六个指定的备课错例。"""

from dataclasses import dataclass

from .plan import Plan


def events(metric="count", **fields):
    return Plan(source="lesson_buybacks", metric=metric, **fields)


def catalog(metric="count", **fields):
    return Plan(source="lesson_announcements", metric=metric, **fields)


@dataclass(frozen=True)
class Question:
    text: str
    gold: Plan
    trap: Plan | None = None
    field: str | None = None


Q = (
    Question(
        "截至回放时点，2025 年首次推出回购的公司有多少家？",
        events("companies", year_by="first_plan_date", year=2025),
    ),
    Question("更正仍属原方案，截至回放时点已抽取的回购共有多少轮？", events(), catalog(), "dedup"),
    Question(
        "已抽取的回购中，排除阶段含“终止”的轮次后还剩多少轮？阶段未知保留。",
        events(stage="not_terminated"),
        events(),
        "sample",
    ),
    Question(
        "同一轮多份进展只算一次，当前最新阶段含“进展”的有多少轮？",
        events(stage="progress"),
        catalog(stage="progress"),
        "dedup",
    ),
    Question(
        "已披露金额上限的轮次，平均金额上限是多少元？",
        events("avg_upper"),
        events("avg_lower"),
        "sample",
    ),
    Question(
        "2025 年内变为可用的回购公告有几份？",
        catalog(year_by="available_at", year=2025),
        catalog(year_by="announced_at", year=2025),
        "cutoff",
    ),
    Question(
        "未披露下限的单列，其余轮次的平均金额下限是多少元？",
        events("avg_lower"),
        events("avg_lower_zero"),
        "nulls",
    ),
    Question(
        "2025 年按挂网时间，各交易所分别发布多少份回购公告？",
        catalog(year_by="announced_at", year=2025, group="exchange"),
    ),
    Question("截至回放时点，最新公告未披露回购金额下限的有多少轮？", events("missing_lower")),
    Question(
        "截至回放时点，深市发布过回购公告的公司有多少家？", catalog("companies", exchange="SZ")
    ),
)


def items():
    return [{"no": no, "text": q.text} for no, q in enumerate(Q, 1)]
