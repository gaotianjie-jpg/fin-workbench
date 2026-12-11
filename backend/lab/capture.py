"""把一段代码里发给网关的请求和网关的返回原样记下来（密钥打码），课上教读 JSON 用。

    with capture() as records:
        llm.chat(...)
    records[0]["request"]["body"]      # 发出去的 JSON
    records[0]["response"]["body"]     # 非流式：返回的整个 JSON
    records[0]["response"]["chunks"]   # 流式：一片一片的原样；["assembled"] 是拼起来的样子

调模型仍然只走 backend.common.llm。这里做的是在它用的 HTTP 传输层外面套一层"旁听"：
只有处在 capture() 里的那个调用会被记录，别的请求原样通过。
"""

import json
import re
import threading
from contextlib import contextmanager
from contextvars import ContextVar

import httpx

from backend.common import llm

_ACTIVE: ContextVar[list | None] = ContextVar("lab_capture", default=None)
_LOCK = threading.Lock()
SECRET = re.compile(r"sk-[A-Za-z0-9_-]{8,}")
RESPONSE_HEADERS = ("content-type", "retry-after", "x-litellm-call-id", "x-litellm-model-name",
                    "x-litellm-model-group", "x-litellm-response-cost", "x-litellm-key-spend",
                    "x-litellm-response-duration-ms", "x-ratelimit-api_key-limit-requests",
                    "x-ratelimit-api_key-remaining-requests")


def mask(text):
    """密钥只留最后四位。"""
    return SECRET.sub(lambda match: "sk-****" + match.group()[-4:], text)


class _Tee(httpx.SyncByteStream):
    def __init__(self, inner, sink):
        self.inner, self.sink = inner, sink

    def __iter__(self):
        for chunk in self.inner:
            self.sink.append(chunk)
            yield chunk

    def close(self):
        self.inner.close()


class _Tap(httpx.BaseTransport):
    """包住真正的传输层。连接池是共用的，所以客户端关闭时不跟着关。"""

    def __init__(self, inner=None):
        self.inner = inner or httpx.HTTPTransport(trust_env=False)

    def handle_request(self, request):
        records = _ACTIVE.get()
        if records is None:
            return self.inner.handle_request(request)
        request.headers["accept-encoding"] = "identity"  # 要原样的字，不要压缩过的
        try:
            body = json.loads(request.read())
        except ValueError:
            body = None
        record = {
            "request": {
                "method": request.method, "url": str(request.url),
                "headers": {name: mask(value) for name, value in request.headers.items()
                            if name in ("authorization", "content-type", "x-request-id", "traceparent")},
                "body": body,
            },
            "response": None, "_sink": [],
        }
        records.append(record)
        response = self.inner.handle_request(request)
        record["response"] = {
            "status": response.status_code,
            "headers": {name: response.headers[name] for name in RESPONSE_HEADERS
                        if name in response.headers},
        }
        if hasattr(response, "_content"):
            # 内容已经整个在手上了（测试用的替身传输层就是这样），不会再经过流。
            record["_sink"].append(response.content)
        else:
            response.stream = _Tee(response.stream, record["_sink"])
        return response

    def close(self):
        pass


def _install():
    with _LOCK:
        if not isinstance(llm.TRANSPORT, _Tap):
            llm.TRANSPORT = _Tap(llm.TRANSPORT)


def _finish(record):
    """把收到的字节整理成能看的样子：整个 JSON，或者流式的分片加拼好的全貌。"""
    raw = b"".join(record.pop("_sink", [])).decode("utf-8", "replace")
    response = record["response"]
    if response is None:
        return
    if "text/event-stream" in response["headers"].get("content-type", ""):
        chunks = []
        for line in raw.splitlines():
            if line.startswith("data:") and line[5:].strip() != "[DONE]":
                try:
                    chunks.append(json.loads(line[5:]))
                except ValueError:
                    chunks.append({"无法解析的一行": line[:500]})
        response.update(stream=True, chunks=chunks, assembled=assemble(chunks))
        return
    response["stream"] = False
    try:
        response["body"] = json.loads(raw)
    except ValueError:
        response["body"] = mask(raw[:5000])


def assemble(chunks):
    """把流式分片拼成和非流式返回同样形状的一个对象，方便对照着读。"""
    content, reasoning, finish, usage, first = [], [], None, None, {}
    for chunk in chunks:
        if not isinstance(chunk, dict):
            continue
        first = first or chunk
        if isinstance(chunk.get("usage"), dict):
            usage = chunk["usage"]
        for choice in chunk.get("choices") or ():
            delta = choice.get("delta") or {}
            content.append(delta.get("content") or "")
            reasoning.append(delta.get("reasoning_content") or "")
            finish = choice.get("finish_reason") or finish
    message = {"role": "assistant", "content": "".join(content)}
    if any(reasoning):
        message["reasoning_content"] = "".join(reasoning)
    return {"id": first.get("id"), "model": first.get("model"), "object": "chat.completion",
            "choices": [{"index": 0, "message": message, "finish_reason": finish}], "usage": usage}


@contextmanager
def capture():
    """with 块里经 llm 发出的每次调用记一条，退出时整理好。"""
    _install()
    records = []
    token = _ACTIVE.set(records)
    try:
        yield records
    finally:
        _ACTIVE.reset(token)
        for record in records:
            _finish(record)
