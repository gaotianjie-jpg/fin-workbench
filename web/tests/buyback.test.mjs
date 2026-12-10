import assert from "node:assert/strict";
import test from "node:test";
import { amountRange, assemblePrompt, dictionaryMarkdown, formatYuan, rulesDraft, sameSpec, specProblem } from "../lib/buyback.js";

const spec = { fields: {
  first_plan_date: { label: "首次预案日", kind: "date", definition: "董事会审议通过日" },
  stage: { label: "阶段", kind: "choice", definition: "哪一步", options: ["预案", "进展"], multiple: false },
  purpose: { label: "用途", kind: "text", definition: "用来做什么" },
  funding_source: { label: "资金来源", kind: "choice", definition: "钱从哪来", options: ["自有资金", "自筹资金"], multiple: true },
} };

test("金额写成万元和亿元", () => {
  assert.equal(formatYuan("40000000"), "4,000 万元");
  assert.equal(formatYuan(150000000), "1.5 亿元");
  assert.equal(formatYuan(null), "—");
  assert.equal(amountRange("40000000", "60000000"), "4,000 万元 ～ 6,000 万元");
  assert.equal(amountRange(null, "100000000"), "不超过 1 亿元");
});

test("字典的检查和比较", () => {
  assert.equal(specProblem(spec), "");
  const broken = structuredClone(spec);
  broken.fields.stage.options = ["预案", "预案"];
  assert.match(specProblem(broken), /阶段的选项有重复/);
  broken.fields.stage.options = ["预案；进展", "完成"];
  assert.match(specProblem(broken), /不能带分号/);
  assert.ok(sameSpec(spec, structuredClone(spec)));
  const changed = structuredClone(spec);
  changed.fields.funding_source.multiple = false;
  assert.ok(!sameSpec(spec, changed));
});

test("字段字典导出成表", () => {
  const text = dictionaryMarkdown({ version: "v1", spec, date: "2026-12-10", note: "第一版" });
  assert.match(text, /# 回购公告字段字典 v1/);
  assert.match(text, /\| stage \| 阶段 \| 固定选项 \| 哪一步 \| 单选：预案、进展 \| 空 \|/);
  assert.match(text, /\| funding_source \| 资金来源 \| 固定选项 \| 钱从哪来 \| 可多选：自有资金、自筹资金 \| 空 \|/);
  assert.match(text, /\| purpose \| 用途 \| 文本 \|/);
});

test("四块拼成一整段，空着的块不出标题", () => {
  const text = assemblePrompt({ role: "你是录入员。", rules: "1. 只抄原文。", example1: "没写下限就留空。", example2: "", format: "只输出 JSON。" });
  assert.equal(text, "# 角色\n\n你是录入员。\n\n# 规矩\n\n1. 只抄原文。\n\n# 边界反例\n\n反例一：没写下限就留空。\n\n# 输出格式\n\n只输出 JSON。\n");
  assert.ok(!assemblePrompt({ role: "x", rules: "", example1: "", example2: "", format: "" }).includes("规矩"));
});

test("规矩底稿带上字典里的定义，选项字段写明只能选", () => {
  const draft = rulesDraft(spec);
  assert.match(draft, /stage（阶段）：哪一步只能从用户消息给的选项里选一个/);
  assert.match(draft, /funding_source（资金来源）：钱从哪来只能从用户消息给的选项里选，可以多选/);
  assert.match(draft, /purpose（用途）：用来做什么$/m);
});
