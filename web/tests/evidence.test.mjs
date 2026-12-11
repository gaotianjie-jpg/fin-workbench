import assert from "node:assert/strict";
import { test } from "node:test";
import * as textmatch from "../lib/textmatch.js";
import * as pdfpage from "../lib/pdfpage.js";
import * as proxy from "../lib/proxy.js";

test("后端核对的第二处金额跨 PDF 文字块，前方另有相同短引句", () => {
  const items = ["𠮷预算125万元，实际", "回购 25", "万元。"];
  const page = "𠮷预算125万元，实际回购25万元。";
  const quote = "25万元";
  const start = page.lastIndexOf(quote);
  const evidence = { quote, value: quote, quote_start: start, quote_end: start + 4,
    value_start: start, value_end: start + 4 };
  assert.deepEqual(textmatch.positionedQuote(items, page, evidence),
    [{ item: 1, start: 3, end: 5 }, { item: 2, start: 0, end: 2 }]);
  // 两个解析器的文字顺序若不同，不能擅自选另一个金额。
  assert.equal(textmatch.positionedQuote(items.slice(1), page, evidence), null);
  assert.equal(textmatch.positionedQuote(items, page, { ...evidence, quote_start: -1 }), null);
  assert.equal(textmatch.positionedQuote(items, page, { ...evidence, value_start: start - 1 }), null);
});

test("外部 target.page 只接受实际页数内的整数", () => {
  for (const bad of [1.5, -1, 0, 3, NaN, "1", true]) {
    assert.equal(pdfpage.targetPage({ page: bad }, 2), null);
  }
  assert.equal(pdfpage.targetPage({ page: 2 }, 2), 2);
});

test("代理自己生成的 502 禁止缓存", async t => {
  t.mock.method(globalThis, "fetch", async () => { throw new TypeError("offline"); });
  const response = await proxy.forwardResponse("http://fixture.invalid", {});
  assert.equal(response.status, 502);
  assert.equal(response.headers.get("cache-control"), "no-store");
  assert.deepEqual(await response.json(), { detail: "后端暂不可用" });
});
