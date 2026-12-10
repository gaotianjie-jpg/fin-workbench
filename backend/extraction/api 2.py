"""单份公告回购抽取的接口。"""

from fastapi import APIRouter, HTTPException, Query, Request

from . import service

router = APIRouter()


@router.post("/announcements/{announcement_id}/extract")
def extract(
    announcement_id: str,
    request: Request,
    prompt_version: str = Query("v1", description="提示词版本：先找网页上保存的，再找 prompts/buyback_extract/<版本>.md"),
    route: str | None = Query(None, description="网关路由名，缺省用 BUYBACK_MODEL"),
    save: bool = Query(True, description="核对全过时是否入库"),
    report: bool = Query(False, description="核对不通过时也返回 200 和逐字段原因，而不是 422"),
    align: bool = Query(True, description="核对前把只在空格和换行上走样的原句对回原文写法"),
):
    try:
        result = service.extract_announcement(
            announcement_id, prompt_version=prompt_version, route=route, save=save,
            align=align, trace_id=request.state.trace_id,
        )
    except service.ExtractionUnavailable as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    if not result.verified and not report:
        raise HTTPException(422, result.reasons[0])
    return result.as_dict()

