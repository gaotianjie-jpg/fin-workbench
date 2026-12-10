// 岗位和回放时点：浏览器把它们存在 cookie 里，服务端取数和 /api 转发都从 cookie 读出来带给后端。
export const ROLES = [
  { code: "research", name: "研究员" },
  { code: "investment_banking", name: "投行" },
  { code: "compliance", name: "合规" },
  { code: "product", name: "产品负责人" },
];
export const DEFAULT_ROLE = "research";
export const ROLE_COOKIE = "wb_role";
export const AS_OF_COOKIE = "wb_asof";

export function validRole(code) {
  return ROLES.some(role => role.code === code) ? code : DEFAULT_ROLE;
}

export function roleName(code) {
  return ROLES.find(role => role.code === code)?.name || code;
}

// 只接受真实存在的 YYYY-MM-DD，其余一律当作没设（现在）。
export function validDate(text) {
  if (typeof text !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(text)) return "";
  const parsed = new Date(text + "T00:00:00Z");
  return !Number.isNaN(parsed.getTime()) && parsed.toISOString().slice(0, 10) === text ? text : "";
}

export function replayLabel(date) {
  const [year, month, day] = date.split("-").map(Number);
  return `${year} 年 ${month} 月 ${day} 日`;
}
