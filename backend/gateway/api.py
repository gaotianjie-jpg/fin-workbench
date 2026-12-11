"""网关管理的接口：列虚拟密钥、改预算和限流、看改动记录。"""

from fastapi import APIRouter, HTTPException
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from backend.common import db
from backend.common.context import Context

from . import admin

router = APIRouter()


def _admin(call):
    try:
        return call()
    except admin.GatewayAdminError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc


@router.get("/gateway/keys")
def keys():
    """各把虚拟密钥的预算上限、已花、每分钟限次。没配管理密钥时只给应用自己那一把（只读）。"""
    result = {"can_manage": admin.configured(), "keys": [], "app_token": None, "notice": None,
              "durations": [{"value": value, "label": label} for value, label in admin.DURATIONS.items()]}
    try:
        own = admin.own_key()
        result["app_token"] = own["token"]
    except admin.GatewayAdminError as exc:
        own = None
        result["notice"] = f"查不到应用密钥：{exc.detail}"
    if admin.configured():
        try:
            result["keys"] = admin.list_keys()
        except admin.GatewayAdminError as exc:
            result["can_manage"] = False
            result["notice"] = exc.detail
    else:
        result["notice"] = result["notice"] or "后端没有配置管理密钥 LITELLM_MASTER_KEY，只能看、不能改。"
    if own and not any(item["token"] == own["token"] for item in result["keys"]):
        result["keys"].insert(0, own)
    for item in result["keys"]:
        item["is_app"] = item["token"] == result["app_token"]
    result["keys"].sort(key=lambda item: (not item["is_app"], item["alias"] or ""))
    return result


class Limits(BaseModel):
    max_budget: float | None = Field(None, description="花费上限，美元；空表示不设")
    budget_duration: str | None = Field(None, description="清零周期：1d、7d、30d，空表示不清零")
    rpm_limit: int | None = Field(None, description="每分钟最多几次；空表示不限")


@router.post("/gateway/keys/{token}/limits")
def set_limits(token: str, body: Limits, ctx: Context):
    """改一把虚拟密钥的预算和限流，并留一行改动记录。"""
    if not admin.configured():
        raise HTTPException(503, "后端没有配置管理密钥 LITELLM_MASTER_KEY，改不了")
    before = next((item for item in _admin(admin.list_keys) if item["token"] == token), None)
    if before is None:
        raise HTTPException(404, "网关里没有这把密钥")
    after = _admin(lambda: admin.update_limits(
        token, max_budget=body.max_budget, budget_duration=body.budget_duration,
        rpm_limit=body.rpm_limit))
    with db.connect() as conn:
        conn.execute("""
            INSERT INTO gateway_limit_changes (key_token, key_alias, before, after, role_code, trace_id)
            VALUES (%s, %s, %s, %s, %s, %s)
        """, (token, before["alias"], Jsonb({name: before[name] for name in admin.FIELDS}),
              Jsonb({name: after[name] for name in admin.FIELDS}), ctx.role, ctx.trace_id))
    return after


@router.get("/gateway/changes")
def changes(limit: int = 20):
    with db.connect() as conn:
        return {"items": conn.execute("""
            SELECT id, key_token, key_alias, before, after, role_code, created_at
            FROM gateway_limit_changes ORDER BY id DESC LIMIT %s
        """, (max(1, min(limit, 200)),)).fetchall()}
