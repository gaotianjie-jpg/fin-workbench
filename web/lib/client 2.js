// 浏览器里调后端的小帮手：一律走 /api 转发，出错时抛出后端给的中文原因。

export async function api(path, { method = "GET", body, signal } = {}) {
  const response = await fetch("/api" + path, {
    method,
    signal,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) throw await failure(response);
  return response.json();
}

async function failure(response) {
  const detail = await response.json().then(data => data.detail, () => null);
  const message = typeof detail === "string" ? detail
    : Array.isArray(detail) ? "提交的内容不合要求" : `请求失败（${response.status}）`;
  return Object.assign(new Error(message), { status: response.status });
}

// 读后端的流式输出（text/event-stream）。每来一个事件调一次 onEvent(对象)。
// 后端用 backend.common.llm.sse() 发出的事件有三种：
//   {type:"reasoning", text}、{type:"text", text}、{type:"done", usage, trace_id}，出错是 {type:"error", detail}。
export async function streamApi(path, { body, signal, onEvent }) {
  const response = await fetch("/api" + path, {
    method: "POST",
    signal,
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify(body ?? {}),
  });
  if (!response.ok) throw await failure(response);
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += value;
    let end;
    while ((end = buffer.indexOf("\n\n")) !== -1) {
      const block = buffer.slice(0, end);
      buffer = buffer.slice(end + 2);
      for (const line of block.split("\n")) {
        if (line.startsWith("data:")) onEvent(JSON.parse(line.slice(5)));
      }
    }
  }
}

export function setCookie(name, value, days = 30) {
  document.cookie = value
    ? `${name}=${encodeURIComponent(value)}; path=/; max-age=${days * 86400}; samesite=lax`
    : `${name}=; path=/; max-age=0; samesite=lax`;
}
