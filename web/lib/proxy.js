// /api 转发层回给浏览器的响应头。
// 响应内容随岗位和回放时点变，而这两样在 cookie 里、不在地址里，浏览器缓存分不清：
// 不管后端怎么说，一律 no-store，也不带能让浏览器做条件请求的 ETag、Last-Modified。
const PASS = ["content-type", "content-disposition", "content-length", "x-request-id"];

export function responseHeaders(upstream) {
  const out = new Headers({ "Cache-Control": "no-store", "X-Accel-Buffering": "no" });
  for (const name of PASS) {
    const value = upstream.get(name);
    if (value) out.set(name, value);
  }
  return out;
}

export async function forwardResponse(target, init) {
  let upstream;
  try {
    upstream = await fetch(target, init);
  } catch {
    return Response.json({ detail: "后端暂不可用" }, { status: 502, headers: { "Cache-Control": "no-store" } });
  }
  return new Response(upstream.body, { status: upstream.status, headers: responseHeaders(upstream.headers) });
}
