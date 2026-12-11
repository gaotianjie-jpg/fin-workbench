"""模型填写 SELECT 子句。数据库只收到此处根据有限语法生成的单表聚合查询。"""

from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, model_validator

SH = ZoneInfo("Asia/Shanghai")
ROW_LIMIT = 100


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    source: Literal["lesson_announcements", "lesson_buybacks"]
    metric: Literal[
        "count",
        "companies",
        "avg_lower",
        "avg_upper",
        "avg_lower_zero",
        "sum_paid",
        "missing_lower",
    ]
    year_by: Literal["all", "first_plan_date", "announced_at", "available_at"] = "all"
    year: int | None = Field(default=None, ge=2000, le=2100, strict=True)
    stage: Literal["all", "not_terminated", "terminated", "progress"] = "all"
    exchange: Literal["all", "SH", "SZ", "BJ"] = "all"
    security: str | None = Field(default=None, pattern=r"^[0-9]{6}\.(SH|SZ|BJ)$", max_length=9)
    group: Literal["all", "exchange"] = "all"

    @model_validator(mode="after")
    def check_columns(self):
        if (self.year_by == "all") != (self.year is None):
            raise ValueError("限定年份必须同时选定归年字段")
        if self.source == "lesson_announcements":
            if (
                self.stage not in ("all", "progress")
                or self.metric not in ("count", "companies")
                or self.year_by == "first_plan_date"
            ):
                raise ValueError("公告目录没有抽取字段")
        elif self.year_by == "announced_at" or self.group == "exchange" or self.exchange != "all":
            raise ValueError("此事件视图未开放这些统计维度")
        return self


METRICS = {
    "count": ("count(*)", "统计行数"),
    "companies": ("count(DISTINCT security_code)", "数不同证券代码，一家公司只算一次"),
    "avg_lower": ("avg(amount_lower)", "对披露的金额下限求平均，单位元"),
    "avg_upper": ("avg(amount_upper)", "对披露的金额上限求平均，单位元"),
    "avg_lower_zero": ("avg(coalesce(amount_lower, 0))", "未披露的下限填零后求平均，单位元"),
    "sum_paid": ("sum(repurchased_amount)", "合计披露的已回购金额，单位元"),
    "missing_lower": ("count(*) - count(amount_lower)", "数未披露金额下限的轮次"),
}
AMOUNT_COL = {
    "avg_lower": "amount_lower",
    "avg_lower_zero": "amount_lower",
    "avg_upper": "amount_upper",
    "sum_paid": "repurchased_amount",
    "missing_lower": "amount_lower",
}
STAGES = {
    "all": ("", "保留全部阶段"),
    "not_terminated": (
        "coalesce(stage, '') NOT LIKE '%终止%'",
        "排除入库阶段值含“终止”的轮次，保留阶段未知",
    ),
    "terminated": ("stage LIKE '%终止%'", "只数入库阶段值含“终止”的轮次"),
    "progress": ("stage LIKE '%进展%'", "只数入库阶段值含“进展”的轮次"),
}
YEAR_LABEL = {
    "first_plan_date": "首次预案日",
    "announced_at": "挂网时间",
    "available_at": "可用时间",
}


def compile_plan(plan: Plan, cutoff: datetime):
    """生成 SQL、逐句说明和同源口径卡。所有插入的值经枚举、范围或完整格式校验。"""
    plan = Plan.model_validate(plan.model_dump())
    is_catalog = plan.source == "lesson_announcements"
    measure, meaning = METRICS[plan.metric]
    selects = [f"{measure} AS answer"]
    if col := AMOUNT_COL.get(plan.metric):
        selects.append(f"count(*) - count({col}) AS missing")
    if plan.group == "exchange":
        selects.insert(0, "exchange AS group_name")
    clauses = ["SELECT " + ", ".join(selects), "FROM public." + plan.source]
    source = (
        "标题含回购的公告目录" if is_catalog else "已抽取且可用的回购事件，每轮截至时点的最新公告"
    )
    explanation = [meaning, "从" + source + "取数"]
    conditions = []
    sample = [source]
    if is_catalog:
        conditions.append("topic = 'share_buyback'")
        if plan.stage == "progress":
            conditions.append("title LIKE '%进展%'")
            sample.append("按公告标题含“进展”筛选，每份进展公告各算一份")
    if plan.year is not None:
        column = plan.year_by
        start = f"'{plan.year}-01-01'"
        end = f"'{plan.year + 1}-01-01'"
        if column != "first_plan_date":
            start = f"'{plan.year}-01-01 00:00+08'::timestamptz"
            end = f"'{plan.year + 1}-01-01 00:00+08'::timestamptz"
        conditions.extend([f"{column} >= {start}", f"{column} < {end}"])
        sample.append(f"{YEAR_LABEL[column]}在{plan.year}年（上海时间）")
    if not is_catalog:
        if condition := STAGES[plan.stage][0]:
            conditions.append(condition)
        sample.extend([STAGES[plan.stage][1], "尚无回购类型字段，含注销等类型"])
    if plan.security:
        conditions.append(f"security_code = '{plan.security}'")
        sample.append("股票 " + plan.security)
    if plan.exchange != "all":
        conditions.append(f"exchange = '{plan.exchange}'")
        sample.append(f"交易所 {plan.exchange}")
    where_sql = " WHERE " + " AND ".join(conditions) if conditions else ""
    if conditions:
        clauses.append("WHERE " + " AND ".join(conditions))
        explanation.append("只保留" + "；".join(sample))
    if plan.group == "exchange":
        clauses += ["GROUP BY exchange", "ORDER BY exchange NULLS LAST"]
        explanation += ["各交易所分别统计，交易所未知单列", "按交易所排序"]
        sample.append("各交易所分别统计")
    clauses.append(f"LIMIT {ROW_LIMIT}")
    explanation.append(f"最多返回 {ROW_LIMIT} 行")
    grain = (
        "每份公告按编号计一次"
        if is_catalog
        else "证券代码和首次预案日相同算一轮，缺预案日按公告编号单列"
    )
    nulls = "不要求金额字段有值"
    if plan.metric in AMOUNT_COL:
        nulls = (
            "未披露值填 0"
            if plan.metric == "avg_lower_zero"
            else "未披露数单列，求和或平均只用已披露值，全空时结果为空"
        )
    if plan.year_by == "first_plan_date":
        nulls += "；首次预案日未知无法归年，排除并另报数量"
    card = {
        "sample": "；".join([*sample, meaning]),
        "cutoff": cutoff.astimezone(SH).isoformat()
        + (f"；按{YEAR_LABEL[plan.year_by]}归年" if plan.year else ""),
        "dedup": grain + "；" + meaning,
        "nulls": nulls,
    }
    return {
        "sql": "\n".join(clauses),
        "card": card,
        "explanation": explanation,
        "where_sql": where_sql,
    }


def query_rows(conn, plan, cutoff):
    # 所有确认、准备标准答案和评测共用本入口。执行可选字段也必须由受限编译器生成。
    statement = compile_plan(plan, cutoff)["sql"]
    conn.execute("SET LOCAL statement_timeout = '4s'")
    rows = conn.execute(statement).fetchall()
    if plan.year_by == "first_plan_date":
        # 和主查询使用同一快照，同样的股票、阶段过滤，仅去掉归年条件。
        fallback = plan.model_copy(update={"year": None, "year_by": "all", "metric": "count"})
        base = compile_plan(fallback, cutoff)["sql"].split("\nLIMIT")[0]
        cond = " AND " if "\nWHERE " in base else "\nWHERE "
        missing_dates = conn.execute(base + cond + "first_plan_date IS NULL").fetchone()["answer"]
        for row in rows:
            row["missing_dates"] = missing_dates
    return rows


def detail_rows(conn, plan, cutoff):
    """从同一时点、同一筛选范围中取参与统计的来源。按公司计数时一家公司示例一份。"""
    where = compile_plan(plan, cutoff)["where_sql"]
    columns = ["announcement_id", "security_code"]
    if plan.source == "lesson_announcements":
        columns.extend(["title", "exchange"])
    else:
        columns.append("stage")
        if col := AMOUNT_COL.get(plan.metric):
            columns.append(col)
            if plan.metric != "avg_lower_zero":
                op = " IS NULL" if plan.metric == "missing_lower" else " IS NOT NULL"
                where += (" AND " if where else " WHERE ") + col + op
    unique = "DISTINCT ON (security_code) " if plan.metric == "companies" else ""
    sql = f"SELECT {unique}{', '.join(columns)} FROM public.{plan.source}{where}"
    return conn.execute(sql + " ORDER BY security_code, announcement_id LIMIT 5").fetchall()
