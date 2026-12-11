export const fields = {
  amount_lower: "计划金额下限（元）", amount_upper: "计划金额上限（元）",
  price_cap: "价格上限（元/股）", repurchased_amount: "已回购金额（元）",
};

export function reportHref(run, status = "", page = 1) {
  const q = new URLSearchParams({ run: String(run) });
  if (status) q.set("status", status);
  if (page > 1) q.set("page", String(page));
  return "/reconciliation?" + q;
}

export function originalHref(id) {
  return "/events/" + encodeURIComponent(id);
}

export function exportHref(run) {
  return "/api/reconciliation/export?run=" + encodeURIComponent(run);
}
