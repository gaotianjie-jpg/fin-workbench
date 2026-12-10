"""全系统调大模型的唯一入口：走本机网关，每次调用（成功失败都算）记一行 llm_calls。

实测过的两件事决定了这里的写法：
- 这些模型默认先"思考"再回答，思考的 token 照样计费，所以请求一律显式带
  enable_thinking，缺省关。
- 费用：非流式取响应头 x-litellm-response-cost；流式时这个头是 0，要带
  stream_options.include_usage，从最后一个分片的 usage.cost 取。两种取法都和网关
  自己的 LiteLLM_SpendLogs.spend 逐笔核对过。
"""

import json
import logging
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

from . import db

log = logging.getLogger(__name__)
TRACE_ID = re.compile(r"[0-9a-f]{32}")
DEFAULT_TIMEOUT = 120.0
TRANSPORT = None  # 测试时换成 httpx.MockTransport


def _client(timeout):
    return httpx.Client(trust_env=False, timeout=timeout, transport=TRANSPORT)


class LLMError(Exception):
    """调模型失败。status_code 是建议回给网页的 HTTP 状态，status 是记进 llm_calls 的状态。"""

    status_code = 502
    status = "gateway_error"
    detail = "模型网关调用失败"

    def __init__(self, detail=None, *, reason=None):
        super().__init__(detail or self.detail)
        self.detail = detail or self.detail
        self.reason = reason or self.detail


class LLMNotConfigured(LLMError):
    status_code, status, detail = 503, "not_configured", "请先配置网关虚拟密钥 LITELLM_API_KEY"


class LLMTimeout(LLMError):
    status_code, status, detail = 504, "timeout", "模型网关超时"


class LLMRateLimited(LLMError):
    status_code, status, detail = 429, "rate_limited", "模型网关限流或预算已用尽"


class LLMGatewayError(LLMError):
    status_code, status, detail = 502, "gateway_error", "模型网关调用失败"


class LLMBadResponse(LLMError):
    status_code, status, detail = 502, "bad_response", "模型返回的格式不对"


@dataclass
class LLMResult:
    text: str
    route: str
    purpose: str
    trace_id: str
    data: Any = None  # json_mode 时解析好的对象
    reasoning: str | None = None  # 开思考时的思考内容
    tool_calls: list | None = None
    model: str | None = None  # 网关实际转给的模型，如 dashscope/qwen3.7-plus
    input_tokens: int | None = None
    output_tokens: int | None = None  # 含思考
    reasoning_tokens: int | None = None
    cost_usd: Decimal | None = None
    ttft_ms: int | None = None  # 首字延迟：发出请求到收到回答正文第一个字；非流式为 None
    total_ms: int = 0
    finish_reason: str | None = None
    gateway_call_id: str | None = None
    streamed: bool = False

    def usage(self):
        """给接口返回用的一小块：token、费用、耗时。"""
        return {
            "input_tokens": self.input_tokens, "output_tokens": self.output_tokens,
            "reasoning_tokens": self.reasoning_tokens,
            "cost_usd": None if self.cost_usd is None else format(self.cost_usd, "f"),
            "ttft_ms": self.ttft_ms, "total_ms": self.total_ms,
        }


@dataclass
class _Call:
    """一次调用的参数和计时，流式和非流式共用。"""

    messages: list
    route: str
    purpose: str
    json_mode: bool = False
    temperature: float | None = None
    thinking: bool = False
    max_tokens: int | None = None
    timeout: float = DEFAULT_TIMEOUT
    trace_id: str | None = None
    tools: list | None = None
    tool_choice: Any = None
    extra: dict | None = None
    streamed: bool = False
    started: float = field(default_factory=time.monotonic)

    def __post_init__(self):
        if not self.purpose or not self.purpose.strip():
            raise ValueError("purpose 必填：说明这次调用的用途，如 extract、qa")
        if not self.route:
            raise ValueError("route 必填：网关里的路由名，如 buyback")
        if not self.trace_id or not TRACE_ID.fullmatch(self.trace_id):
            self.trace_id = uuid.uuid4().hex

    def body(self):
        body = {"model": self.route, "messages": self.messages, "enable_thinking": bool(self.thinking)}
        if self.json_mode:
            body["response_format"] = {"type": "json_object"}
        if self.temperature is not None:
            body["temperature"] = self.temperature
        if self.max_tokens is not None:
            body["max_tokens"] = self.max_tokens
        if self.tools:
            body["tools"] = self.tools
            if self.tool_choice is not None:
                body["tool_choice"] = self.tool_choice
        if self.streamed:
            body["stream"] = True
            body["stream_options"] = {"include_usage": True}
        body.update(self.extra or {})
        return body

    def request(self):
        key = os.getenv("LITELLM_API_KEY", "").strip()
        base = os.getenv("LITELLM_BASE_URL", "").strip()
        if not key or not base:
            raise LLMNotConfigured()
        headers = {
            "Authorization": "Bearer " + key,
            "X-Request-ID": self.trace_id,
            "traceparent": f"00-{self.trace_id}-{uuid.uuid4().hex[:16]}-01",
        }
        return base.rstrip("/") + "/chat/completions", headers

    def elapsed_ms(self):
        return int((time.monotonic() - self.started) * 1000)

    def result(self, text, **values):
        return LLMResult(text=text, route=self.route, purpose=self.purpose, trace_id=self.trace_id,
                         streamed=self.streamed, total_ms=self.elapsed_ms(), **values)

    def fail(self, error, partial=None):
        """失败也记一行；已经花掉的 token 和费用照记。"""
        partial = partial or {}
        _record({
            **_row(self, partial.get("model"), partial.get("usage"), partial.get("cost"),
                   partial.get("ttft_ms"), partial.get("call_id")),
            "status": error.status, "error": str(error.reason)[:500],
        })
        return error


def chat(messages, *, route, purpose, json_mode=False, temperature=None, thinking=False,
         max_tokens=None, stream=False, timeout=DEFAULT_TIMEOUT, trace_id=None, tools=None,
         tool_choice=None, extra=None) -> LLMResult:
    """调一次模型，等它答完再返回。

    route 是网关路由名；purpose 是用途标签，记进 llm_calls 供各课统计。
    json_mode=True 时要求模型输出 JSON 并解析进 result.data（提示词里要出现 JSON 字样）。
    stream=True 时内部走流式、收齐再返回，这样能量到首字延迟。
    失败抛 LLMError 的子类：LLMTimeout、LLMRateLimited、LLMGatewayError、
    LLMBadResponse、LLMNotConfigured。
    """
    if stream:
        running = chat_stream(
            messages, route=route, purpose=purpose, json_mode=json_mode, temperature=temperature,
            thinking=thinking, max_tokens=max_tokens, timeout=timeout, trace_id=trace_id,
            tools=tools, tool_choice=tool_choice, extra=extra,
        )
        for _ in running.events():
            pass
        return running.result
    call = _Call(messages, route, purpose, json_mode, temperature, thinking, max_tokens, timeout,
                 trace_id, tools, tool_choice, extra)
    try:
        url, headers = call.request()
    except LLMError as error:
        raise call.fail(error) from None
    try:
        with _client(call.timeout) as client:
            response = client.post(url, headers=headers, json=call.body())
    except httpx.TimeoutException as exc:
        raise call.fail(LLMTimeout()) from exc
    except httpx.HTTPError as exc:
        raise call.fail(LLMGatewayError(reason=f"连不上网关：{type(exc).__name__}")) from exc
    partial = {"call_id": response.headers.get("x-litellm-call-id"),
               "model": response.headers.get("x-litellm-model-name")}
    if response.status_code >= 400:
        raise call.fail(_http_error(response.status_code, response.text), partial)
    try:
        envelope = response.json()
        message = envelope["choices"][0]["message"]
        text = message.get("content") or ""
        usage = envelope.get("usage") or {}
        if not isinstance(text, str) or not isinstance(usage, dict):
            raise TypeError("content 或 usage 的类型不对")
        finish = envelope["choices"][0].get("finish_reason")
    except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
        raise call.fail(LLMBadResponse("模型网关返回格式错误", reason=repr(exc)), partial) from exc
    partial["model"] = partial["model"] or envelope.get("model")
    partial["usage"] = usage
    partial["cost"] = _decimal(response.headers.get("x-litellm-response-cost"), usage.get("cost"))
    return _finish(call, text, message.get("reasoning_content"), message.get("tool_calls"),
                   finish, partial)


def chat_stream(messages, *, route, purpose, json_mode=False, temperature=None, thinking=False,
                max_tokens=None, timeout=DEFAULT_TIMEOUT, trace_id=None, tools=None,
                tool_choice=None, extra=None) -> "LLMStream":
    """流式调用。for 循环逐段拿回答正文；循环结束后 .result 是完整的 LLMResult。

    要同时拿思考内容，用 .events()，它逐个给出 ("reasoning" 或 "text", 文字)。
    timeout 是整次调用的总时限。
    """
    return LLMStream(_Call(messages, route, purpose, json_mode, temperature, thinking, max_tokens,
                           timeout, trace_id, tools, tool_choice, extra, streamed=True))


class LLMStream:
    def __init__(self, call):
        self.call = call
        self.result: LLMResult | None = None
        self.trace_id = call.trace_id

    def __iter__(self):
        for kind, piece in self.events():
            if kind == "text":
                yield piece

    def events(self):
        call = self.call
        partial, done = {}, False
        text, reasoning, tools, finish = [], [], {}, None
        try:
            url, headers = call.request()
            with _client(call.timeout) as client, \
                    client.stream("POST", url, headers=headers, json=call.body()) as response:
                partial["call_id"] = response.headers.get("x-litellm-call-id")
                partial["model"] = response.headers.get("x-litellm-model-name")
                header_cost = response.headers.get("x-litellm-response-cost")
                if response.status_code >= 400:
                    response.read()
                    raise _http_error(response.status_code, response.text)
                for line in response.iter_lines():
                    if call.elapsed_ms() > call.timeout * 1000:
                        raise LLMTimeout()
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        break
                    chunk = json.loads(payload)
                    if "error" in chunk:
                        raise LLMGatewayError(reason=_reason(chunk["error"]))
                    if isinstance(chunk.get("usage"), dict):
                        partial["usage"] = chunk["usage"]
                    for choice in chunk.get("choices") or ():
                        delta = choice.get("delta") or {}
                        finish = choice.get("finish_reason") or finish
                        thought, piece = delta.get("reasoning_content"), delta.get("content")
                        calls = delta.get("tool_calls") or ()
                        if (piece or calls) and "ttft_ms" not in partial:
                            partial["ttft_ms"] = call.elapsed_ms()
                        for item in calls:
                            slot = tools.setdefault(item.get("index", 0), {
                                "id": None, "type": "function",
                                "function": {"name": "", "arguments": ""}})
                            slot["id"] = item.get("id") or slot["id"]
                            function = item.get("function") or {}
                            slot["function"]["name"] += function.get("name") or ""
                            slot["function"]["arguments"] += function.get("arguments") or ""
                        if thought:
                            reasoning.append(thought)
                            yield "reasoning", thought
                        if piece:
                            text.append(piece)
                            yield "text", piece
            partial["cost"] = _decimal((partial.get("usage") or {}).get("cost"), header_cost)
            if "usage" not in partial and not text and not tools:
                raise LLMBadResponse("模型网关返回格式错误", reason="流里没有内容也没有用量")
            self.result = _finish(call, "".join(text), "".join(reasoning) or None,
                                  [tools[i] for i in sorted(tools)] or None, finish, partial)
            done = True
        except LLMError as error:
            done = True
            # _finish 里解析 JSON 失败时已经记过一行，这里不重复记。
            if not getattr(error, "recorded", False):
                call.fail(error, partial)
            raise
        except httpx.TimeoutException as exc:
            done = True
            raise call.fail(LLMTimeout(), partial) from exc
        except httpx.HTTPError as exc:
            done = True
            raise call.fail(
                LLMGatewayError(reason=f"连不上网关或连接中断：{type(exc).__name__}"), partial
            ) from exc
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            done = True
            raise call.fail(LLMBadResponse("模型网关返回格式错误", reason=repr(exc)), partial) from exc
        finally:
            if not done:
                # 调用方没读完就走了（例如浏览器断开），照样留一行。
                error = LLMError(reason="调用方提前结束了流")
                error.status = "aborted"
                call.fail(error, partial)


def sse(stream, *, done=None):
    """把一次流式调用包成给浏览器的 SSE 响应（text/event-stream），接口里直接 return。

    逐个事件是一行 data: 加 JSON：{"type": "reasoning" | "text", "text": ...}，
    最后一个是 {"type": "done", "usage": {...}, "model": ..., "trace_id": ...}，done 里可以
    再塞自己的字段（传一个接收 LLMResult、返回字典的函数）。中途出错发 {"type": "error", "detail": ...}。
    网页用 web/lib/client.js 的 streamApi 读。
    """
    from fastapi.responses import StreamingResponse

    def line(payload):
        return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"

    def events():
        try:
            for kind, piece in stream.events():
                yield line({"type": kind, "text": piece})
            result = stream.result
            yield line({"type": "done", "usage": result.usage(), "model": result.model,
                        "trace_id": result.trace_id, **(done(result) if done else {})})
        except LLMError as error:
            yield line({"type": "error", "detail": error.detail, "status": error.status_code})

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def _finish(call, text, reasoning, tool_calls, finish, partial):
    usage = partial.get("usage") or {}
    details = usage.get("completion_tokens_details") or {}
    result = call.result(
        text, reasoning=reasoning or None, tool_calls=tool_calls or None, model=partial.get("model"),
        input_tokens=_integer(usage.get("prompt_tokens")),
        output_tokens=_integer(usage.get("completion_tokens")),
        reasoning_tokens=_integer(details.get("reasoning_tokens"))
        if usage.get("completion_tokens") is not None else None,
        cost_usd=partial.get("cost"), ttft_ms=partial.get("ttft_ms"), finish_reason=finish,
        gateway_call_id=partial.get("call_id"),
    )
    if result.reasoning_tokens is None and result.output_tokens is not None:
        result.reasoning_tokens = 0
    if call.json_mode:
        try:
            result.data = json.loads(text)
        except ValueError as exc:
            error = call.fail(LLMBadResponse("模型没有按要求输出 JSON", reason=text[:200]), partial)
            error.recorded = True
            raise error from exc
    _record({**_row(call, result.model, usage, result.cost_usd, result.ttft_ms,
                    result.gateway_call_id), "status": "ok", "error": None})
    return result


def _row(call, model, usage, cost, ttft_ms, call_id):
    usage = usage or {}
    details = usage.get("completion_tokens_details") or {}
    output = _integer(usage.get("completion_tokens"))
    return {
        "trace_id": call.trace_id, "purpose": call.purpose, "route": call.route, "model": model,
        "input_tokens": _integer(usage.get("prompt_tokens")), "output_tokens": output,
        "reasoning_tokens": None if output is None else (_integer(details.get("reasoning_tokens")) or 0),
        "cost_usd": cost, "ttft_ms": ttft_ms, "total_ms": call.elapsed_ms(),
        "streamed": call.streamed, "thinking": bool(call.thinking), "gateway_call_id": call_id,
    }


INSERT = """
    INSERT INTO llm_calls (trace_id, purpose, route, model, input_tokens, output_tokens,
        reasoning_tokens, cost_usd, ttft_ms, total_ms, status, error, streamed, thinking,
        gateway_call_id)
    VALUES (%(trace_id)s, %(purpose)s, %(route)s, %(model)s, %(input_tokens)s, %(output_tokens)s,
        %(reasoning_tokens)s, %(cost_usd)s, %(ttft_ms)s, %(total_ms)s, %(status)s, %(error)s,
        %(streamed)s, %(thinking)s, %(gateway_call_id)s)
"""


def _record(row):
    """写 llm_calls。用单独的短连接，不受调用方事务回滚影响；写不进去只记日志。"""
    if not os.getenv("DATABASE_URL"):
        return
    try:
        with db.connect(autocommit=True, timeout=2) as conn:
            conn.execute(INSERT, row)
    except Exception:
        log.warning("llm_calls 写入失败，本次调用未记账", exc_info=True)


def _http_error(status, body):
    reason = f"HTTP {status}：{_reason(body)}"
    lowered = reason.lower()
    if status == 429 or "budget" in lowered or "rate limit" in lowered:
        return LLMRateLimited(reason=reason)
    if status in (401, 403):
        return LLMNotConfigured("网关虚拟密钥无效或无权使用这条路由", reason=reason)
    if status in (408, 504):
        return LLMTimeout(reason=reason)
    return LLMGatewayError(reason=reason)


def _reason(error):
    """从网关的错误体里取一句人能看懂的原因，不带请求内容。"""
    if isinstance(error, str):
        try:
            error = json.loads(error).get("error", error)
        except (ValueError, AttributeError):
            pass
    if isinstance(error, dict):
        error = error.get("message") or error
    return str(error)[:300]


def _integer(value):
    return value if type(value) is int and value >= 0 else None


def _decimal(*candidates):
    """取第一个大于零的金额；都没有时退回第一个能解析的值（可能是 0）。"""
    parsed = []
    for raw in candidates:
        if raw is None:
            continue
        try:
            value = Decimal(str(raw))
        except InvalidOperation:
            continue
        if value.is_finite() and value >= 0:
            # 网关头里的金额带浮点尾数（如 0.0017875999999999999），收到 10 位小数。
            parsed.append(value.quantize(Decimal("1e-10")).normalize())
    return next((v for v in parsed if v > 0), parsed[0] if parsed else None)


STATS = """
    SELECT purpose, route, model, count(*) AS calls,
           count(*) FILTER (WHERE status = 'ok') AS ok,
           sum(cost_usd) AS cost_total,
           avg(cost_usd) FILTER (WHERE status = 'ok') AS cost_avg,
           avg(input_tokens) FILTER (WHERE status = 'ok') AS input_tokens_avg,
           avg(output_tokens) FILTER (WHERE status = 'ok') AS output_tokens_avg,
           avg(reasoning_tokens) FILTER (WHERE status = 'ok') AS reasoning_tokens_avg,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY ttft_ms) FILTER (WHERE status = 'ok') AS ttft_ms_p50,
           percentile_cont(0.95) WITHIN GROUP (ORDER BY ttft_ms) FILTER (WHERE status = 'ok') AS ttft_ms_p95,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY total_ms) FILTER (WHERE status = 'ok') AS total_ms_p50,
           percentile_cont(0.95) WITHIN GROUP (ORDER BY total_ms) FILTER (WHERE status = 'ok') AS total_ms_p95
    FROM llm_calls
    WHERE (%(purpose)s::text IS NULL OR purpose = %(purpose)s)
      AND (%(route)s::text IS NULL OR route = %(route)s)
      AND (%(since)s::timestamptz IS NULL OR created_at >= %(since)s)
      AND (%(trace_id)s::text IS NULL OR trace_id = %(trace_id)s)
    GROUP BY purpose, route, model ORDER BY purpose, route, model
"""


def stats(*, purpose=None, route=None, since=None, trace_id=None, conn=None):
    """按用途、路由、实际模型汇总：次数、单次费用、首字延迟和总耗时的中位数与 95 分位。"""
    values = {"purpose": purpose, "route": route, "since": since, "trace_id": trace_id}
    if conn is not None:
        return conn.execute(STATS, values).fetchall()
    with db.connect() as own:
        return own.execute(STATS, values).fetchall()
