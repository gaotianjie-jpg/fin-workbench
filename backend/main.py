"""HTTP 入口：追踪编号、统一的出错口径，并自动挂上各领域包的接口。

加接口不用改这个文件：在 backend/<领域>/api.py 里导出 router 即可。
"""

import uuid

import psycopg
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from backend import dashboard
from backend.common import routers
from backend.common.context import TRACE_HEADER, TRACE_ID
from backend.common.llm import LLMError

app = FastAPI(title="A 股事件投研工作台", version="0.1.0")
app.include_router(dashboard.router)
DOMAINS = routers.include_all(app)


@app.middleware("http")
async def trace_request(request: Request, call_next):
    # 网页转发来的请求自带追踪编号，沿用它，一个编号从网页串到网关；否则新发一个。
    incoming = request.headers.get(TRACE_HEADER, "")
    request.state.trace_id = incoming if TRACE_ID.fullmatch(incoming) else uuid.uuid4().hex
    response = await call_next(request)
    response.headers[TRACE_HEADER] = request.state.trace_id
    # 几乎所有响应都随岗位或回放时点变，而这两样在请求头里、不在地址里：一律不许缓存。
    response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(psycopg.Error)
async def database_error(request: Request, exc: psycopg.Error):
    return JSONResponse({"detail": "数据库操作失败"}, status_code=503)


@app.exception_handler(LLMError)
async def llm_error(request: Request, exc: LLMError):
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)


@app.get("/health")
def health():
    return {"status": "ok", "version": app.version, "domains": DOMAINS}
