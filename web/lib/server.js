import { randomUUID } from "node:crypto";
import { cookies } from "next/headers";
import { AS_OF_COOKIE, ROLE_COOKIE, validDate, validRole } from "./roles";

export const backend = process.env.BACKEND_URL || "http://backend:8000";

// 当前浏览器选的岗位和回放日期。asOf 为空串表示现在。
export async function workbenchContext() {
  const jar = await cookies();
  return {
    role: validRole(jar.get(ROLE_COOKIE)?.value),
    asOf: validDate(jar.get(AS_OF_COOKIE)?.value),
  };
}

// 发给后端的请求头：岗位、回放时点，外加一个新的追踪编号。
export async function backendHeaders() {
  const { role, asOf } = await workbenchContext();
  const headers = { "X-Workbench-Role": role, "X-Request-ID": randomUUID().replaceAll("-", "") };
  if (asOf) headers["X-Workbench-As-Of"] = asOf;
  return headers;
}

// 服务端组件取数用。失败抛错，错误的 message 是后端给的中文原因。
export async function readBackend(path, { timeout = 4000 } = {}) {
  const response = await fetch(backend + path, {
    cache: "no-store",
    headers: await backendHeaders(),
    signal: AbortSignal.timeout(timeout),
  });
  if (!response.ok) {
    const detail = await response.json().then(body => body.detail, () => null);
    const error = new Error(typeof detail === "string" ? detail : "后端暂不可用");
    error.status = response.status;
    throw error;
  }
  return response.json();
}

// 读不到就给 fallback，不让一块数据拖垮整页。
export async function readBackendOr(path, fallback, options) {
  try {
    return await readBackend(path, options);
  } catch {
    return fallback;
  }
}

export async function serviceHealth() {
  const probes = [
    ["PostgreSQL", backend + "/health/db"],
    ["LiteLLM", process.env.LITELLM_HEALTH_URL || "http://litellm:4000/health/liveliness"],
    ["Phoenix", process.env.PHOENIX_HEALTH_URL || "http://phoenix:6006/healthz"],
    ["FastAPI", backend + "/health"],
  ];
  const results = await Promise.all(probes.map(async ([name, url]) => {
    try {
      const response = await fetch(url, { cache: "no-store", signal: AbortSignal.timeout(3000) });
      await response.body?.cancel();
      return { name, ok: response.ok };
    } catch {
      return { name, ok: false };
    }
  }));
  return [...results, { name: "Next.js", ok: true }];
}
