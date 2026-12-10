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

// ---- GPT 审查之后补的回归 ----
import { plainText } from "../lib/format.js";
import { parsePage } from "../lib/pdfpage.js";
import { responseHeaders } from "../lib/proxy.js";
import { readEventStream } from "../lib/sse.js";

test("原句定位：区间一律是 UTF-16 下标，能直接拿去 slice（审查第 12 条）", () => {
  const rare = "𠮷上限12元";  // 𠮷 在辅助平面，占两个 UTF-16 单元
  const [range] = findQuote([rare], "12元");
  assert.equal(rare.slice(range.start, range.end), "12元");
  const items = ["甲𠮷乙 丙", "𠀋丁12", "元戊"];
  const ranges = findQuote(items, "𠮷乙丙𠀋丁12元");
  assert.deepEqual(ranges.map(({ item, start, end }) => items[item].slice(start, end)), ["𠮷乙 丙", "𠀋丁12", "元"]);
  const [whole] = findQuote(["𠮷"], "𠮷");
  assert.deepEqual(whole, { item: 0, start: 0, end: 2 });
});

test("页码输入：只收范围内的整数（审查第 12 条）", () => {
  assert.equal(parsePage("2", 5), 2);
  assert.equal(parsePage(" 5 ", 5), 5);
  assert.equal(parsePage(3, 5), 3);
  for (const bad of ["1.5", 1.5, "0", "6", "-1", "2e0", "", "二", null, undefined, NaN, "1 2"]) {
    assert.equal(parsePage(bad, 5), null, String(bad));
  }
  assert.equal(parsePage("1", 0), null);
});

function streamOf(...parts) {
  const encoder = new TextEncoder();
  return new ReadableStream({ start(controller) {
    for (const part of parts) controller.enqueue(typeof part === "string" ? encoder.encode(part) : part);
    controller.close();
  } });
}
const line = event => `data: ${JSON.stringify(event)}\n\n`;

test("流式读取：正常结束、中途断了、后端报错三种情况分得开（审查第 6 条）", async () => {
  const seen = [];
  const done = { type: "done", usage: { total_ms: 5 } };
  const ended = await readEventStream(streamOf(line({ type: "text", text: "你" }), line(done)), event => seen.push(event));
  assert.deepEqual(ended, done);
  assert.deepEqual(seen.map(event => event.type), ["text", "done"]);

  await assert.rejects(
    readEventStream(streamOf(line({ type: "text", text: "半句" })), () => {}),
    error => error.incomplete === true && /没有传完/.test(error.message));
  await assert.rejects(readEventStream(streamOf(), () => {}), error => error.incomplete === true);

  const failed = [];
  const error = await readEventStream(streamOf(line({ type: "text", text: "半" }), line({ type: "error", detail: "模型网关超时" })),
    event => failed.push(event));
  assert.equal(error.type, "error");
  assert.equal(failed.length, 2);
});

test("流式读取：事件被切在任意位置（包括汉字中间）都能拼回来", async () => {
  const bytes = new TextEncoder().encode(line({ type: "text", text: "回购𠮷" }) + `data: ${JSON.stringify({ type: "done" })}`);
  for (let cut = 1; cut < bytes.length; cut += 1) {
    const seen = [];
    const ended = await readEventStream(streamOf(bytes.slice(0, cut), bytes.slice(cut)), event => seen.push(event));
    assert.equal(ended.type, "done", `切在 ${cut}`);
    assert.equal(seen[0].text, "回购𠮷");
  }
  await assert.rejects(readEventStream(streamOf("data: {不是 JSON}\n\n"), () => {}), error => error.incomplete === true);
});

test("转发层：不管后端怎么说，响应一律 no-store（审查第 3 条）", () => {
  const out = responseHeaders(new Headers({
    "content-type": "application/pdf", "cache-control": "private, max-age=3600", "x-request-id": "abc",
    "content-disposition": "inline", "set-cookie": "a=b", etag: "\"v1\"", "last-modified": "Thu, 10 Dec 2026 00:00:00 GMT",
  }));
  assert.equal(out.get("cache-control"), "no-store");
  assert.equal(out.get("content-type"), "application/pdf");
  assert.equal(out.get("x-request-id"), "abc");
  for (const dropped of ["set-cookie", "etag", "last-modified"]) assert.equal(out.get(dropped), null);
  assert.equal(responseHeaders(new Headers()).get("cache-control"), "no-store");
});

test("展示任意形状的值都不会把对象交给页面（审查第 5 条）", () => {
  assert.equal(plainText("进展"), "进展");
  assert.equal(plainText(12.5), "12.5");
  assert.equal(plainText({ 阶段: "进展" }), '{"阶段":"进展"}');
  assert.equal(plainText(["自有资金", 1]), '["自有资金",1]');
  assert.equal(plainText(true), "true");
  assert.equal(plainText(null), null);
  assert.equal(plainText(undefined), null);
  assert.equal(typeof plainText({ toJSON() { throw new Error("坏"); } }), "string");
});
