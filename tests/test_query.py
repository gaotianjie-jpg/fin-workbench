"""自由问和十问共用有类型的 SELECT 子句，错口径即使碰巧同数也应判错。"""

from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from backend.common import llm
from backend.query import generation
from backend.query.api import Draft
from backend.query.plan import Plan, compile_plan
from backend.query.quiz import Q, catalog, events
from backend.query.report import export_report, summarize

MOMENT = datetime(2025, 1, 1, 7, tzinfo=UTC)


def answer(data):
    return llm.LLMResult(text="", data=data, route="qwen-flash", purpose="nl2sql", trace_id="r")


@pytest.mark.parametrize(
    "key,bad",
    [
        ("source", "raw_announcements"),
        ("source", "pg_catalog.pg_tables"),
        ("metric", "UPDATE"),
        ("sql", "SELECT 1; SELECT 2"),
        ("security", "000000.SZ'"),
        ("year", 3000),
        ("year", True),
    ],
)
def test_only_two_relations_and_closed_select_grammar(key, bad):
    with pytest.raises(ValidationError):
        Plan.model_validate({**events().model_dump(), key: bad})


@pytest.mark.parametrize("q", Q)
def test_card_comes_from_spec_and_has_one_explanation_per_clause(q):
    item = compile_plan(q.gold, MOMENT)
    assert set(item["card"]) == {"sample", "cutoff", "dedup", "nulls"}
    assert item["sql"].count("SELECT ") == 1 and "LIMIT 100" in item["sql"]
    assert len(item["sql"].splitlines()) == len(item["explanation"])
    assert item["card"]["cutoff"].startswith("2025-01-01T15:00")
    if q.trap:
        assert item["card"][q.field] != compile_plan(q.trap, MOMENT)["card"][q.field]


def test_prompt_uses_dictionary_and_user_feedback_and_rejects_extra_sql():
    with patch.object(
        llm, "chat", return_value=answer({"from": "lesson_buybacks", "select": "count(*)"})
    ) as chat:
        draft = generation.model_draft("多少轮?", "t", prior="前次查询", comment="按首次预案日去重")
    messages = chat.call_args.args[0]
    for term in ("原文明确披露", "未披露", "份", "NULL", "buyback_event_dictionary", "选项"):
        assert term in messages[0]["content"]
    assert all(s in messages[1]["content"] for s in ("前次查询", "按首次预案日去重"))
    assert draft["plan"] == events().model_dump() and draft["cost_usd"] is draft["model"] is None
    with (
        patch.object(
            llm,
            "chat",
            return_value=answer(
                {"from": "lesson_buybacks", "select": "count(*)", "sql": "SELECT 1"}
            ),
        ),
        pytest.raises(llm.LLMBadResponse),
    ):
        generation.model_draft("数轮次", "t")
    with (
        patch.object(llm, "chat", return_value=answer({"unsupported": "该问题不在问数范围"})),
        pytest.raises(HTTPException),
    ):
        generation.model_draft("改数据", "t")


def test_rejects_mixed_or_incomplete_modes():
    for value in (
        {},
        {"quiz_no": 1},
        {"question": "  "},
        {"quiz_run": "a" * 32, "quiz_no": 1, "question": "混合"},
    ):
        with pytest.raises(ValidationError):
            Draft(**value)
    with pytest.raises(ValidationError):
        catalog(year=2025)


def test_cost_and_latency_denominators_are_questions_with_all_attempts():
    base = {
        "quiz_no": 1,
        "attempt": 1,
        "total_ms": 10,
        "exec_ms": 3,
        "cost_usd": "0.04",
        "decided": "confirm",
    }
    yes = {"answer_ok": True, "card_ok": True}
    rows = [
        {**base, "grade": yes},
        {
            **base,
            "quiz_no": 2,
            "grade": {"found": True},
            "decided": "reject",
            "cost_usd": None,
            "exec_ms": None,
        },
        {**base, "quiz_no": 2, "attempt": 2, "grade": {"answer_ok": True, "card_ok": False}},
    ]
    s = summarize(rows)
    assert (s["completed"], s["correct"], s["rate"], s["found"], s["planted"]) == (2, 1, 50, 1, 6)
    assert (s["avg_ms"], s["max_ms"], s["cost_known"], s["avg_cost_usd"]) == (
        18,
        23,
        1,
        Decimal("0.04"),
    )
    assert "待提问" in export_report({"summary": s, "turns": []}, "a" * 32)["markdown"]


def test_partial_billing_uses_only_finite_costs_and_can_be_recorded():
    rows = [
        {"quiz_no": no, "attempt": 1, "total_ms": 10, "exec_ms": 2, "cost_usd": cost,
         "decided": "confirm", "grade": {"answer_ok": True, "card_ok": True}}
        for no, cost in enumerate(["0.001", "0", "0", "NaN", None], 1)
    ]
    stats = summarize(rows)
    assert stats["cost_known"] == 3
    assert stats["avg_cost_usd"] == Decimal("0.000333333333")
