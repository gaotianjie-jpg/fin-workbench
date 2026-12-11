import assert from "node:assert/strict";
import test from "node:test";
import { annualRows, compareCost, compareRuns, costSheetMarkdown, listCostCny, priceFor } from "../lib/cost.js";

const pricing = { usd_cny: 7, priced_on: "2026-12-10", source: "测试单价",
  models: [{ model: "qwen3.7-plus", routes: ["buyback"], input: 2, output: 8 }],
  volumes: [{ label: "全读", count: 720000, note: "全市场" }, { label: "只读回购", count: 27000, note: "取上限" }] };

test("按实际模型名或路由名找单价", () => {
  assert.equal(priceFor(pricing, "x", "dashscope/qwen3.7-plus").input, 2);
  assert.equal(priceFor(pricing, "buyback", null).output, 8);
  assert.equal(priceFor(pricing, "none", "other"), null);
});

test("单份费用和一年的账", () => {
  const price = pricing.models[0];
  assert.equal(listCostCny(price, 5000, 500), 0.014);
  const rows = annualRows(price, pricing.volumes, [{ label: "思考关", input: 5000, output: 500 }]);
  assert.deepEqual(rows.map(row => Math.round(row.yearly)), [10080, 378]);
  assert.equal(listCostCny(null, 1, 1), null);
});

test("网关记账和标价复算的差", () => {
  const compared = compareCost(0.003, 0.014, 7);
  assert.ok(Math.abs(compared.gatewayCny - 0.021) < 1e-12);
  assert.equal(Math.round(compared.diffPct), 50);
  assert.equal(compareCost(null, 1, 7), null);
});

test("命中缓存的输入按缓存价复算，再和网关记的比", () => {
  const price = pricing.models[0];
  assert.ok(Math.abs(listCostCny(price, 5000, 500, 4000, 0.2) - 0.0076) < 1e-12);
  const runs = [{ status: "ok", cost_usd: "0.003", input_tokens: 5000, output_tokens: 500, cached_tokens: 0 },
    { status: "ok", cost_usd: "0.0016286", input_tokens: 5000, output_tokens: 500, cached_tokens: 4000 }, { status: "timeout" }];
  const compared = compareRuns(runs, price, { usd_cny: 7, cache_rate: 0.2 });
  assert.equal(compared.runs, 2);
  assert.equal(compared.cached, 1);
  assert.equal(Math.round(compared.diffPct), 50);
  assert.equal(compareRuns([{ status: "timeout" }], price, pricing), null);
});

test("测算表：量得到的填数，量不到的留空给课上填", () => {
  const price = pricing.models[0];
  const batch = { params: { route: "buyback", n: 2, prompt_version: "ref", announcement_id: "demo-1", title: "示例公司：回购方案", thinking: false },
    runs: [{ seq: 1, status: "ok", model: "dashscope/qwen3.7-plus", input_tokens: 5000, output_tokens: 500, reasoning_tokens: 0, ttft_ms: 900, total_ms: 8000, cost_usd: "0.003" },
      { seq: 2, status: "rate_limited", http_status: 429 }],
    summary: { input_tokens: 5000, output_tokens: 500, reasoning_tokens: 0, ttft_ms: 900, total_ms: 8000, cost_usd: 0.003,
      consistency: { compared_runs: 2, same: 7, total: 8, fields: [{ field: "stage", same: false, values: ["预案", null] }, { field: "purpose", same: true, values: ["a", "a"] }] } } };
  const burst = { runs: [{ seq: 1, http_status: 200, status: "ok" }, { seq: 2, http_status: 429, status: "rate_limited", error: "Rate limit exceeded" }] };
  const text = costSheetMarkdown({ date: "2026-12-10", pricing, price, batch, burst, appKey: { max_budget: 1, budget_duration: "1d", rpm_limit: 60 },
    rows: annualRows(price, pricing.volumes, [{ label: "思考关", input: 5000, output: 500 }]) });
  assert.match(text, /\| 1 \| 5000 \| 500 \| 0 \| 0\.9 \| 8\.0 \| 0\.003 \| 0\.01400 \|/);
  assert.match(text, /2 次字段完全一致：7\/8。不一致的字段：stage（"预案" \/ 空）/);
  assert.match(text, /网关多记 50%/);
  assert.match(text, /\| 全读 \| 720,000 \| 思考关 \| 0\.01400 \| 10,080 \|/);
  assert.match(text, /\| 2 \| 429 \| Rate limit exceeded \|/);
  assert.match(text, /1 美元（每天清零）/);
  assert.match(text, /百炼控制台 \| 月度消费限额 \| 【课上填】/);
});
