"""预测规则卡。历史版本与当时的登记窗口一同保留。"""

from typing import Literal

from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field


class RuleChoices(BaseModel):
    pool: Literal["first_plan", "all"] = "first_plan"
    calibration_limit_pp: float = Field(default=5, gt=0, le=100)
    note: str = Field(default="", max_length=1200)


def latest(conn):
    row = conn.execute("""
        SELECT id, choices, note, role_code, created_at FROM predict_rule_cards
        WHERE NOT app_is_replay() OR created_at <= app_as_of() ORDER BY id DESC LIMIT 1
    """).fetchone()
    if row:
        return row
    return {
        "id": None,
        "choices": {"pool": "first_plan", "calibration_limit_pp": 5},
        "note": "",
        "role_code": None,
        "created_at": None,
    }


def save(conn, form, role):
    row = conn.execute(
        """
        INSERT INTO predict_rule_cards (choices,note,role_code)
        VALUES (%s,%s,%s) RETURNING id, choices, note, role_code, created_at
    """,
        (Jsonb(form.model_dump(exclude={"note"})), form.note, role),
    ).fetchone()
    return row
