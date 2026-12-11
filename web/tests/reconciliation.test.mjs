import assert from "node:assert/strict";
import test from "node:test";
import { exportHref, originalHref, reportHref } from "../lib/reconciliation.js";

test("差异分类、翻页、原件与导出固定到选中的快照", () => {
  assert.equal(reportHref(9,"different",2),"/reconciliation?run=9&status=different&page=2");
  assert.equal(reportHref(9),"/reconciliation?run=9");
  assert.equal(originalHref("示例/3"),"/events/" + encodeURIComponent("示例/3"));
  assert.equal(exportHref(9),"/api/reconciliation/export?run=9");
});

test("差异页给出分母、仅核公告存在的份数、两边原数、原件入口和快照导出", async () => {
  const { component } = await import("./render-component.mjs");
  const { renderToStaticMarkup } = await import("react-dom/server");
  const ui = component("../components/ui/basic.js", {});
  const report = {
    run: {id:8,start_date:"2025-01-01",end_date:"2025-01-02",observed_at:"2025-01-03T10:00:00Z",source:{rows:2,codes:1}},
    stats: {rate:50,total:2,checked:1,fields:1,presence_only:1,counts:{matched:1,different:1},reasons:{definition:0}},
    items:[{code:"011111",report_day:"2025-01-02",status:"different",announcement_ids:["example-1"],reason:null,
      comparison:{fields:[{field:"amount_upper",ours:"100000",theirs:"10000",equal:false}],plans:[]}}],
    rule:"相同证券日只计一次",labels:{matched:"一致",different:"数字不一致"},reasons:{definition:"口径不同"},
  };
  const { default: Page } = component("../app/reconciliation/page.js", {
    "../../components/ui": ui, "./Review": () => null,
    "../../lib/format": await import("../lib/format.js"),
    "../../lib/reconciliation": await import("../lib/reconciliation.js"),
    "../../lib/server": {
      readBackend: async path => { assert.equal(path, "/reconciliation?offset=0&limit=25&status=different&run=8"); return report; },
      workbenchContext: async () => ({asOf:"2025-01-05"}),
    }
  });
  const html=renderToStaticMarkup(await Page({searchParams:{run:"8",status:"different"}}));
  assert.match(html,/1 \/ 2 个证券日/);
  assert.match(html,/只核存在的一致/);
  assert.match(html,/100000 \/ 10000/);
  assert.match(html,/href="\/events\/example-1"/);
  assert.match(html,/href="\/api\/reconciliation\/export\?run=8"/);
  assert.match(html,/待核对/);
});
