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
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

from . import db
from .text import clean_text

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


class LLMIncomplete(LLMError):
    """流式回答没有正常结束：既没收到结束原因，也没收到 [DONE]。"""

    status_code, status, detail = 502, "incomplete", "模型的回答没有传完就断了"


# 这几项由 chat 的参数决定并记进账本，不许从 extra 里改。
RESERVED = frozenset({"model", "messages", "enable_thinking", "stream", "stream_options"})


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
    reasoning_tokens: int | None = None  # 网关给了思考正文却没给数时为 None（不知道）
    cost_usd: Decimal | None = None
    ttft_ms: int | None = None  # 首字延迟：请求发出到收到回答正文第一段；非流式、没有正文时为 None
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
    started: float | None = None  # 请求真正发出的时刻，首字延迟和总耗时都从这里算

    def __post_init__(self):
        if not self.purpose or not self.purpose.strip():
            raise ValueError("purpose 必填：说明这次调用的用途，如 extract、qa")
        if not self.route:
            raise ValueError("route 必填：网关里的路由名，如 buyback")
        clash = sorted(set(self.extra or {}) & RESERVED)
        if clash:
            # 账上记的路由、思考开关、是否流式必须和实际发出去的一致。
            raise ValueError(f"extra 里不能带 {'、'.join(clash)}：请用 chat 的同名参数")
        if not self.trace_id or not TRACE_ID.fullmatch(self.trace_id):
            self.trace_id = uuid.uuid4().hex

    def body(self):
        body = dict(self.extra or {})
        body.update(model=self.route, messages=self.messages, enable_thinking=bool(self.thinking))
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

    def start(self):
        self.started = time.monotonic()

    def elapsed_ms(self):
        return 0 if self.started is None else int((time.monotonic() - self.started) * 1000)

    def fail(self, error, partial=None):
        """失败也记一行；已经收到的 token 和费用照记。返回 error，方便 raise call.fail(...)。"""
        _record({**_row(self, partial or {}), "status": error.status, "error": clean_text(str(error.reason)[:500])})
        error.recorded = True
        return error


def chat(messages, *, route, purpose, json_mode=False, temperature=None, thinking=False,
         max_tokens=None, stream=False, timeout=DEFAULT_TIMEOUT, trace_id=None, tools=None,
         tool_choice=None, extra=None) -> LLMResult:
    """调一次模型，等它答完再返回。

    route 是网关路由名；purpose 是用途标签，记进 llm_calls 供各课统计。
    json_mode=True 时要求模型输出 JSON 并解析进 result.data（提示词里要出现 JSON 字样）。
    stream=True 时内部走流式、收齐再返回，这样能量到首字延迟。
    extra 是原样并进请求体的其他参数（如 top_p），不能带 model、messages、enable_thinking、
    stream、stream_options。
    失败抛 LLMError 的子类：LLMTimeout、LLMRateLimited、LLMGatewayError、LLMBadResponse、
    LLMIncomplete（流没传完就断了）、LLMNotConfigured。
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
    partial = {}
    response = None
    try:
        url, headers = call.request()
        call.start()
        with _client(call.timeout) as client, \
                client.stream("POST", url, headers=headers, json=call.body()) as response:
            partial.update(call_id=response.headers.get("x-litellm-call-id"),
                           model=response.headers.get("x-litellm-model-name"),
                           header_cost=response.headers.get("x-litellm-response-cost"))
            response.read()
        if response.status_code >= 400:
            if problem := _usage_problem(partial):
                raise LLMBadResponse(reason=problem)
            raise _classify(response.status_code, _reason(response.text))
        try:
            envelope = response.json()
            if not isinstance(envelope, dict):
                raise TypeError("响应不是对象")
            partial["usage"] = envelope.get("usage")
            partial["body_model"] = envelope.get("model")
            choice = envelope["choices"][0]
            message = choice["message"]
            text = message.get("content") or ""
            if not isinstance(text, str):
                raise TypeError("content 的类型不对")
            thought = message.get("reasoning_content")
            partial["reasoning_seen"] = bool(thought)
            answer = (text, thought if isinstance(thought, str) else None,
                      message.get("tool_calls"), choice.get("finish_reason"))
        except Exception as exc:
            raise LLMBadResponse("模型网关返回格式错误", reason=repr(exc)) from exc
        return _finish(call, *answer, partial)
    except LLMError as error:
        if not getattr(error, "recorded", False):
            call.fail(error, partial)
        raise
    except httpx.HTTPError as exc:
        raise call.fail(_transport_error(exc, response, partial), partial) from exc


def chat_stream(messages, *, route, purpose, json_mode=False, temperature=None, thinking=False,
                max_tokens=None, timeout=DEFAULT_TIMEOUT, trace_id=None, tools=None,
                tool_choice=None, extra=None) -> "LLMStream":
    """流式调用。for 循环逐段拿回答正文；循环结束后 .result 是完整的 LLMResult。

    要同时拿思考内容，用 .events()，它逐个给出 ("reasoning" 或 "text", 文字)。
    请求在开始迭代时才发出，计时也从那一刻起。timeout 是整次调用的总时限。
    流没有正常结束（既没有结束原因也没有 [DONE]）时，迭代到最后抛 LLMIncomplete。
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
        partial, settled = {}, False
        text, reasoning, tools, finish, ended = [], [], {}, None, False
        response = None
        try:
            url, headers = call.request()
            call.start()
            with _client(call.timeout) as client, \
                    client.stream("POST", url, headers=headers, json=call.body()) as response:
                partial.update(call_id=response.headers.get("x-litellm-call-id"),
                               model=response.headers.get("x-litellm-model-name"))
                if response.status_code >= 400:
                    response.read()
                    raise _classify(response.status_code, _reason(response.text))
                for line in response.iter_lines():
                    received_ms = call.elapsed_ms()
                    if received_ms > call.timeout * 1000:
                        raise LLMTimeout()
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        ended = True
                        break
                    chunk = json.loads(payload)
                    if not isinstance(chunk, dict):
                        raise LLMBadResponse("模型网关返回格式错误", reason="流里的分片不是对象")
                    if chunk.get("usage") is not None:
                        partial["usage"] = chunk["usage"]
                        if problem := _usage_problem(partial):
                            raise LLMBadResponse(reason=problem)
                    if isinstance(chunk.get("model"), str) and chunk["model"].strip():
                        partial["body_model"] = chunk["model"]
                    if chunk.get("error") is not None:
                        raise _stream_error(chunk["error"])
                    for choice in chunk.get("choices") or ():
                        delta = choice.get("delta") or {}
                        if choice.get("finish_reason"):
                            finish, ended = choice["finish_reason"], True
                        thought, piece = delta.get("reasoning_content"), delta.get("content")
                        for item in delta.get("tool_calls") or ():
                            slot = tools.setdefault(item.get("index", 0), {
                                "id": None, "type": "function",
                                "function": {"name": "", "arguments": ""}})
                            slot["id"] = item.get("id") or slot["id"]
                            function = item.get("function") or {}
                            slot["function"]["name"] += function.get("name") or ""
                            slot["function"]["arguments"] += function.get("arguments") or ""
                        if piece:
                            partial.setdefault("ttft_ms", received_ms)
                        if thought:
                            partial["reasoning_seen"] = True
                            reasoning.append(thought)
                            yield "reasoning", clean_text(thought)
                        if piece:
                            text.append(piece)
                            yield "text", clean_text(piece)
            if not ended:
                raise LLMIncomplete()
            if not (text or tools or _has_usage(partial.get("usage") or {})):
                raise LLMBadResponse(reason="已收到结束标志，缺少正文、工具调用或用量")
            self.result = _finish(call, "".join(text), "".join(reasoning) or None,
                                  [tools[i] for i in sorted(tools)] or None, finish, partial)
            settled = True
        except LLMError as error:
            settled = True
            if not getattr(error, "recorded", False):
                call.fail(error, partial)
            raise
        except httpx.HTTPError as exc:
            settled = True
            raise call.fail(_transport_error(exc, response, partial), partial) from exc
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
            settled = True
            raise call.fail(LLMBadResponse("模型网关返回格式错误", reason=repr(exc)), partial) from exc
        finally:
            if not settled:
                # 调用方没读完就走了（例如浏览器断开），照样留一行，已收到的用量和费用照记。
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
        return f"data: {clean_text(json.dumps(payload, ensure_ascii=False))}\n\n"

    def events():
        try:
            for kind, piece in stream.events():
                yield line({"type": kind, "text": piece})
            result = stream.result
            yield line({"type": "done", "usage": result.usage(), "model": result.model,
                        "trace_id": result.trace_id, **(done(result) if done else {})})
        except LLMError as error:
            event = {"type": "error", "detail": clean_text(error.detail), "status": error.status_code}
            if isinstance(error, LLMIncomplete):
                event["incomplete"] = True
            yield line(event)

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def _finish(call, text, reasoning, tool_calls, finish, partial):
    problem = _usage_problem(partial)
    if problem:
        # 回答拿到了，但用量结构不对，记不准账：按格式错误处理，能认出来的数照记。
        raise call.fail(LLMBadResponse("模型网关返回格式错误", reason=problem), partial)
    row = _row(call, partial)
    result = LLMResult(
        text=clean_text(text), route=call.route, purpose=call.purpose, trace_id=call.trace_id,
        streamed=call.streamed, total_ms=row["total_ms"], reasoning=clean_text(reasoning) if reasoning else None,
        tool_calls=tool_calls or None, model=row["model"], input_tokens=row["input_tokens"],
        output_tokens=row["output_tokens"], reasoning_tokens=row["reasoning_tokens"],
        cost_usd=row["cost_usd"], ttft_ms=row["ttft_ms"], finish_reason=finish,
        gateway_call_id=row["gateway_call_id"],
    )
    if call.json_mode:
        try:
            result.data = json.loads(text)
        except (ValueError, RecursionError) as exc:
            raise call.fail(LLMBadResponse("模型没有按要求输出 JSON", reason=text[:200]), partial) from exc
    _record({**row, "status": "ok", "error": None})
    return result


def _usage_problem(partial):
    """用量给了但结构不对时返回原因；没给或结构正常返回 None。"""
    header = partial.get("header_cost")
    if header is not None and _decimal(header) is None:
        return "费用响应头不合法"
    usage = partial.get("usage")
    if usage is None:
        return None
    if not isinstance(usage, dict):
        return "usage 不是对象"
    for key, value in usage.items():
        if value is None:
            continue
        if key.endswith("_tokens_details"):
            if not isinstance(value, dict):
                return f"{key} 不是对象"
            for name, count in value.items():
                if name.endswith("_tokens") and count is not None and _integer(count) is None:
                    return f"{key}.{name} 不是有效的 token 数"
        elif key.endswith("_tokens") and _integer(value) is None:
            return f"{key} 不是有效的 token 数"
        elif key == "cost" and (type(value) not in (int, float) or _decimal(value) is None):
            return "usage.cost 不是有效的美元金额"
    return None


def _has_usage(usage):
    """已经验证过类型的账单，至少要有一项实际数值。"""
    for key, value in usage.items():
        if (key.endswith("_tokens") or key == "cost") and value is not None:
            return True
        if key.endswith("_tokens_details") and value and any(
            name.endswith("_tokens") and count is not None for name, count in value.items()
        ):
            return True
    return False


def _row(call, partial):
    """从已经收到的东西里拼出账本的一行。任何形状的输入都不抛异常。"""
    usage = partial.get("usage") if isinstance(partial.get("usage"), dict) else {}
    details = usage.get("completion_tokens_details")
    output = _integer(usage.get("completion_tokens"))
    reasoning = _integer(details.get("reasoning_tokens")) if isinstance(details, dict) else None
    if reasoning is None and details is None and output is not None and not partial.get("reasoning_seen"):
        # 没有思考正文、也没有明细：就是没思考。给了思考正文却没给数的，留空表示不知道。
        reasoning = 0
    model = next((name for name in (partial.get("model"), partial.get("body_model"))
                  if isinstance(name, str) and name.strip()), None)
    cost = partial.get("header_cost")
    if call.streamed or cost is None:
        amount = usage.get("cost")
        cost = amount if type(amount) in (int, float) else None
    return {
        "trace_id": call.trace_id, "purpose": call.purpose, "route": call.route,
        "model": clean_text(model) if model else None,
        "input_tokens": _integer(usage.get("prompt_tokens")), "output_tokens": output,
        "reasoning_tokens": reasoning,
        "cost_usd": _decimal(cost),
        "ttft_ms": partial.get("ttft_ms"), "total_ms": call.elapsed_ms(),
        "streamed": call.streamed, "thinking": bool(call.thinking),
        "gateway_call_id": partial.get("call_id"),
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


def _transport_error(exc, response, partial):
    if problem := _usage_problem(partial):
        return LLMBadResponse(reason=problem)
    if response is not None and response.is_success and response.num_bytes_downloaded:
        return LLMIncomplete(reason=f"传输中断：{type(exc).__name__}")
    if isinstance(exc, httpx.TimeoutException):
        return LLMTimeout()
    return LLMGatewayError(reason=f"连不上网关：{type(exc).__name__}")


def _classify(status, reason):
    """按 HTTP 状态码（或流里带的错误码）和原因文字，归到有名字的异常。"""
    reason = f"{status}：{reason}"
    lowered = reason.lower()
    if status == 429 or "budget" in lowered or "rate limit" in lowered:
        return LLMRateLimited(reason=reason)
    if status in (401, 403):
        return LLMNotConfigured("网关虚拟密钥无效或无权使用这条路由", reason=reason)
    if status in (408, 504):
        return LLMTimeout(reason=reason)
    return LLMGatewayError(reason=reason)


def _stream_error(error):
    """流里带的错误和 HTTP 层的错误走同一套分类；没给错误码的按网关错误算。"""
    code = error.get("code") if isinstance(error, dict) else None
    try:
        status = int(code)
    except (TypeError, ValueError, OverflowError):
        status = 502
    return _classify(status if 400 <= status <= 599 else 502, _reason(error))


def _reason(error):
    """从网关的错误体里取一句人能看懂的原因，不带请求内容。"""
    if isinstance(error, str):
        try:
            error = json.loads(error).get("error", error)
        except (ValueError, AttributeError, RecursionError):
            pass
    if isinstance(error, dict):
        message, kind = error.get("message"), error.get("type")
        error = f"{message or ''}（{kind}）" if kind else (message or error)
    return str(error)[:300]


def _integer(value):
    return value if type(value) is int and 0 <= value <= 2**31 - 1 else None


def _decimal(*candidates):
    """取第一个大于零的金额；都没有时退回第一个能解析的值（可能是 0）。"""
    parsed = []
    for raw in candidates:
        if raw is None:
            continue
        try:
            value = Decimal(str(raw))
            # 单次费用最多一百万美元；账本保留十位小数以消除网关浮点尾数。
            if value.is_finite() and 0 <= value <= 1_000_000:
                parsed.append(value.quantize(Decimal("1e-10")).normalize())
        except (ValueError, InvalidOperation):
            continue
    return next((v for v in parsed if v > 0), parsed[0] if parsed else None)


STATS = """
    SELECT purpose, route, model, count(*) AS calls,
           count(*) FILTER (WHERE status = 'ok') AS ok,
           sum(known_cost) AS cost_total,
           count(known_cost) AS cost_known,
           avg(known_cost) AS cost_avg,
           avg(input_tokens) FILTER (WHERE status = 'ok') AS input_tokens_avg,
           avg(output_tokens) FILTER (WHERE status = 'ok') AS output_tokens_avg,
           avg(reasoning_tokens) FILTER (WHERE status = 'ok') AS reasoning_tokens_avg,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY ttft_ms) FILTER (WHERE status = 'ok') AS ttft_ms_p50,
           percentile_cont(0.95) WITHIN GROUP (ORDER BY ttft_ms) FILTER (WHERE status = 'ok') AS ttft_ms_p95,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY total_ms) FILTER (WHERE status = 'ok') AS total_ms_p50,
           percentile_cont(0.95) WITHIN GROUP (ORDER BY total_ms) FILTER (WHERE status = 'ok') AS total_ms_p95
    FROM (
        SELECT *, CASE WHEN status = 'ok' AND cost_usd > '-Infinity' AND cost_usd < 'Infinity'
                       THEN cost_usd END AS known_cost
        FROM llm_calls
    ) AS calls
    WHERE (%(purpose)s::text IS NULL OR purpose = %(purpose)s)
      AND (%(route)s::text IS NULL OR route = %(route)s)
      AND (%(since)s::timestamptz IS NULL OR created_at >= %(since)s)
      AND (%(trace_id)s::text IS NULL OR trace_id = %(trace_id)s)
    GROUP BY purpose, route, model ORDER BY purpose, route, model
"""


def stats(*, purpose=None, route=None, since=None, trace_id=None, conn=None):
    """按用途、路由、实际模型汇总：次数、单次费用、首字延迟和总耗时的中位数与 95 分位。

    cost_total、cost_avg、cost_known 都只统计费用有限的成功调用，和 ok 对照看覆盖面。
    """
    values = {"purpose": purpose, "route": route, "since": since, "trace_id": trace_id}
    if conn is not None:
        return conn.execute(STATS, values).fetchall()
    with db.connect() as own:
        return own.execute(STATS, values).fetchall()
