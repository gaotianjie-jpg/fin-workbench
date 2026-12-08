const backend = process.env.BACKEND_URL || "http://backend:8000";

export async function readBackend(path) {
  const response = await fetch(backend + path, {
    cache: "no-store",
    signal: AbortSignal.timeout(4000),
  });
  if (!response.ok) throw new Error("后端暂不可用");
  return response.json();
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
