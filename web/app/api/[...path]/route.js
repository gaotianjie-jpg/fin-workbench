// 浏览器里调后端一律走 /api/...：原样转给后端，自动带上岗位、回放时点和追踪编号。
// 响应体不落地、边到边转，所以后端的流式输出（SSE）和大文件都能直接穿过去。
import { responseHeaders } from "../../../lib/proxy";
import { backend, backendHeaders } from "../../../lib/server";

export const dynamic = "force-dynamic";
const PASS_REQUEST = ["content-type", "accept"];

async function forward(request, { params }) {
  const { path } = await params;
  const target = backend + "/" + path.map(encodeURIComponent).join("/") + new URL(request.url).search;
  const headers = await backendHeaders();
  for (const name of PASS_REQUEST) {
    const value = request.headers.get(name);
    if (value) headers[name] = value;
  }
  const init = { method: request.method, headers, cache: "no-store", redirect: "manual" };
  if (request.method !== "GET" && request.method !== "HEAD") {
    init.body = request.body;
    init.duplex = "half";
  }
  let upstream;
  try {
    upstream = await fetch(target, init);
  } catch {
    return Response.json({ detail: "后端暂不可用" }, { status: 502 });
  }
  return new Response(upstream.body, { status: upstream.status, headers: responseHeaders(upstream.headers) });
}

export { forward as GET, forward as POST, forward as PUT, forward as DELETE, forward as PATCH };
