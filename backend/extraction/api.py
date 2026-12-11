"""单份公告回购抽取的接口。"""

from fastapi import APIRouter, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from backend.common.context import Context

from . import service

router = APIRouter()


@router.post("/announcements/{announcement_id}/extract")
def extract(
    announcement_id: str,
    ctx: Context,
    prompt_version: str = Query("v1", description="提示词版本：先找网页上保存的，再找 prompts/buyback_extract/<版本>.md"),
    route: str | None = Query(None, description="网关路由名，缺省用 BUYBACK_MODEL"),
    save: bool = Query(True, description="核对全过时是否入库"),
    report: bool = Query(False, description="核对不通过时也返回 200 和逐字段原因，而不是 422"),
    align: bool = Query(True, description="核对前把只在空格和换行上走样的原句对回原文写法"),
    dictionary_version: str | None = Query(None, description="字段字典版本；缺省用这版提示词配的那一版"),
):
    try:
        result = service.extract_announcement(
            announcement_id, prompt_version=prompt_version, route=route, save=save,
            align=align, trace_id=ctx.trace_id, as_of=ctx.as_of,
            dictionary_version=dictionary_version,
        )
    except service.ExtractionUnavailable as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    body = result.as_dict()
    if not result.verified and not report:
        # 状态码和 detail 保持原样（第一条原因），响应体另带完整的逐字段结果。
        return JSONResponse(jsonable_encoder({**body, "detail": result.reasons[0]}), status_code=422)
    if result.save_error:
        return JSONResponse(jsonable_encoder({**body, "detail": result.save_error}), status_code=502)
    return body



# 字段字典、事件雷达的接口写在 desk_api.py，挂在同一个 router 上。
from . import desk_api

router.include_router(desk_api.router)
