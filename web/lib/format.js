// 全站统一的数字和时间写法。
const shanghai = { timeZone: "Asia/Shanghai", hour12: false };
const dateTime = new Intl.DateTimeFormat("zh-CN", { ...shanghai, dateStyle: "short", timeStyle: "medium" });
const dateOnly = new Intl.DateTimeFormat("zh-CN", { ...shanghai, dateStyle: "short" });

export const formatTime = value => value ? dateTime.format(new Date(value)) : "—";
export const formatDate = value => value ? dateOnly.format(new Date(value)) : "—";

export function formatNumber(value, digits = 2) {
  if (value == null || value === "" || !Number.isFinite(Number(value))) return "—";
  return Number(value).toLocaleString("zh-CN", { maximumFractionDigits: digits });
}

// 美元金额：小钱保留到能看出差别的位数。
export function formatUsd(value) {
  if (value == null || value === "" || !Number.isFinite(Number(value))) return "—";
  const amount = Number(value);
  return "$" + amount.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: amount < 1 ? 5 : 2 });
}

// 把任意形状的值变成可以直接放进页面的文字：对象、数组转成 JSON，空值返回 null。
// 模型偶尔会把该是文字的地方写成对象，直接交给 React 渲染会让整页报错。
export function plainText(value) {
  if (value == null) return null;
  if (typeof value === "string") return value;
  if (typeof value === "object") {
    try {
      return JSON.stringify(value) ?? String(value);
    } catch {
      return "（无法显示的内容）";
    }
  }
  return String(value);
}

export const formatMs = value => value == null ? "—" : value >= 1000 ? `${(value / 1000).toFixed(1)} 秒` : `${Math.round(value)} 毫秒`;
