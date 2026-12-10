// 页码输入的校验：只认 1 到总页数之间的整数，别的一律当作没输（返回 null）。
export function parsePage(value, pages) {
  const text = typeof value === "number" ? String(value) : typeof value === "string" ? value.trim() : "";
  if (!/^[0-9]+$/.test(text)) return null;
  const page = Number(text);
  return Number.isSafeInteger(page) && page >= 1 && page <= pages ? page : null;
}

export function targetPage(target, pages) {
  const page = target?.page;
  return Number.isSafeInteger(page) && page >= 1 && page <= pages ? page : null;
}
