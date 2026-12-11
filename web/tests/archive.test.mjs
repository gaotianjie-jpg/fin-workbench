import assert from "node:assert/strict";
import { test } from "node:test";
import { renderToStaticMarkup } from "react-dom/server";
import { component } from "./render-component.mjs";

test("归档页区分公告份数、物理文件、已盘点扫描件和待补失败", async () => {
  const ui = component("../components/ui/basic.js", {});
  const fmt = { formatNumber: n => n == null ? "—" : String(n) };
  const {default:Verify} = component("../app/archive/Verify.js", {
    "../../components/ui":ui, "../../lib/format":fmt, "../../lib/client":{api(){}}
  });
  const row={year:2025,total:12,archived:9,inspected_docs:9,inspected_files:8,bytes:536870912,scanned:2};
  const {default:Page} = component("../app/archive/page.js", {
    "./Verify":Verify, "../../components/ui":ui, "../../lib/format":fmt, "../../lib/server":{
      readBackend: async path=>{
        assert.equal(path,"/archive?offset=0");
        return {replay:true,years:[row],failures:[{announcement_id:"demo",security_code:"000000.SZ",reason:"HTTP 410"}],
          audit:{days:3,different:1,net_gap:5,partial:0}};
      }
    }
  });
  const html=renderToStaticMarkup(await Page({searchParams:{}}));
  for(const value of ["9 / 12","已读 8 个物理文件","0.5","HTTP 410",'/events/demo',"抽查校验码","有差额 1 天"]) assert.ok(html.includes(value),value);
  assert.match(html,/<button[^>]+disabled=""[^>]*>抽查校验码/);
});
