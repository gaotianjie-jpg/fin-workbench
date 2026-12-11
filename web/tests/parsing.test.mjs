// 用 Next 随包的 JSX 转译器渲染本页，测试所用公告、金额均为虚构。
import assert from "node:assert/strict";
import { test } from "node:test";
import { component } from "./render-component.mjs";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

test("核验页保留当前公告、物理页和表号，标出金额差异，并提供默认选择、回放和导出", async () => {
  const ui = component("../components/ui/basic.js", {});
  ui.PdfPanel = ({ announcementId, target }) => React.createElement("p", {}, `原件 ${announcementId} 第${target.page}页`);
  const {default: Choice} = component("../app/parsing/Choice.js", {
    "../../components/ui": ui, "../../lib/client": { api: () => {} }
  });
  const metric = {engine: "pdfplumber", documents: 1, required: 1, cells: 1, correct: 1,
    pages: 2, extra: 0, accuracy: 100, seconds_per_page: .02};
  const cell = {text: "120", expected: "120", match: true};
  const grid = {correct: 1, cells: 1, extra: 0, header_rows: [["股本", null], ["股数", "比例"]], unit: "", source_pages: [], grid: [[cell]]};
  const selected = {announcement_id: "demo", page: 2, table: 1, label: "续表", unit: "万元",
    pdfplumber: grid, docling: {...grid, grid: [[{text:"12", expected:"120", match:false}]]}};
  const data = {samples:[{announcement_id:"demo", title:"示例公司", security_code:"000000.SZ"}],
    tables:2, details:[{...selected, page:1}, selected], metrics:{pdfplumber:metric}, licenses:[["Docling","MIT"]],
    choice:{engine:"pdfplumber", created_at:null}};
  const { default: Page } = component("../app/parsing/page.js", {
    "../../components/ui": ui, "./Choice": Choice, "./parsing.module.css": {different: "different"},
    "../../lib/server": {
      readBackend: async path => { assert.equal(path,"/parsing?announcement_id=demo"); return data; },
      workbenchContext: async () => ({asOf:"2025-01-03"})
    }
  });
  const html = renderToStaticMarkup(await Page({searchParams:{announcement_id:"demo", page:"2", table:"1"}}));
  assert.match(html, /原件 demo 第2页/);
  assert.match(html, /class="different">12<small>参考：120/);
  assert.match(html, /\/api\/parsing\/report/);
  assert.match(html, /<option value="pdfplumber" selected/);
  assert.match(html, /disabled="">保存选择/);
  assert.match(html, /股本<\/td><td>↳<\/td><\/tr><tr><td>股数<\/td><td>比例/);
  assert.match(html, /100.00%/);
  assert.match(html, /0.020/);
});
