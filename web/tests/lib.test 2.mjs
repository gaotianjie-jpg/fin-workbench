// 网页纯函数的测试：node --test tests/
import assert from "node:assert/strict";
import { test } from "node:test";
import { diffLines, diffSummary } from "../lib/diff.js";
import { parseInline, parseMarkdown } from "../lib/markdown.js";
import { replayLabel, validDate, validRole } from "../lib/roles.js";
import { findQuote, squeeze } from "../lib/textmatch.js";

test("markdown：标题、段落、列表、引用块、加粗和链接", () => {
  const blocks = parseMarkdown("# 第 2 课\n\n先看**通过率**，\n再看[首页](/)。\n\n- 甲\n- 乙 `x`\n\n1. 一\n2. 二\n\n> 注意\n> 单位");
  assert.deepEqual(blocks.map(block => block.type), ["heading", "paragraph", "list", "list", "quote"]);
  assert.equal(blocks[0].level, 1);
  assert.deepEqual(blocks[1].children.map(node => node.type), ["text", "strong", "text", "link", "text"]);
  assert.equal(blocks[1].children[3].href, "/");
  assert.equal(blocks[2].ordered, false);
  assert.equal(blocks[2].items.length, 2);
  assert.equal(blocks[2].items[1][1].type, "code");
  assert.equal(blocks[3].ordered, true);
  assert.equal(blocks[4].children[0].children[0].text, "注意 单位");
});

test("markdown：危险链接只留文字，尖括号原样当文字", () => {
  assert.deepEqual(parseInline("[点我](javascript:alert(1))")[0], { type: "text", text: "点我" });
  assert.equal(parseInline("[外站](//evil.example)")[0].type, "text");
  assert.deepEqual(parseMarkdown("<script>alert(1)</script>"), [
    { type: "paragraph", children: [{ type: "text", text: "<script>alert(1)</script>" }] }]);
  assert.deepEqual(parseMarkdown(""), []);
});

test("diff：增、删、不变各归各类", () => {
  const rows = diffLines("角色\n规矩一\n输出格式", "角色\n规矩一改\n新增反例\n输出格式");
  assert.deepEqual(rows.map(row => row.type), ["same", "del", "add", "add", "same"]);
  assert.deepEqual(diffSummary(rows), { added: 2, removed: 1 });
  assert.deepEqual(diffSummary(diffLines("同\n样", "同\n样")), { added: 0, removed: 0 });
});

test("原句定位：忽略空白，跨文字块也找得到", () => {
  const items = ["用于员工", "持股计划或者 股权激励。", "资金总额不低于 3,000", " 万元"];
  assert.deepEqual(findQuote(items, "员工\n持股计划"), [{ item: 0, start: 2, end: 4 }, { item: 1, start: 0, end: 4 }]);
  assert.deepEqual(findQuote(items, "3,000万元"), [{ item: 2, start: 8, end: 13 }, { item: 3, start: 1, end: 3 }]);
  assert.equal(findQuote(items, "5,000万元"), null);
  assert.equal(findQuote(items, "  "), null);
  assert.equal(squeeze("回购 股份\n方案"), "回购股份方案");
});

test("岗位和回放日期的校验", () => {
  assert.equal(validRole("compliance"), "compliance");
  assert.equal(validRole("boss"), "research");
  assert.equal(validDate("2025-03-04"), "2025-03-04");
  for (const bad of ["2025-02-30", "2025-3-4", "now", undefined, "2025-03-04T15:00"]) assert.equal(validDate(bad), "");
  assert.equal(replayLabel("2025-03-04"), "2025 年 3 月 4 日");
});
