import { test } from "node:test";
import assert from "node:assert/strict";
import { acceptance, auditText, gain, pct, ruleText } from "../lib/predict.js";
import { tabItems } from "../lib/tabs.js";

test("公共账本标签条同时收录单次调用、预测账本和回测审查", async () => {
  const tabs = await tabItems("ledger-tabs");
  for (const href of ["/ledger/lab", "/ledger/predict", "/ledger/backtest"]) {
    assert.equal(tabs.filter(tab => tab.href === href).length, 1, href);
  }
});

const card = { id: 2, choices: {pool:"first_plan",calibration_limit_pp:5}, note:"复核行业" };
const score = {horizon:20,n:4,model:{n:4,brier:.19,ece:.04,bins:[{low:.7,high:.8,n:4,forecast:.7,actual:.75}]},
  base:{n:4,brier:.24,ece:.1},version:"版本甲"};
const live = {scores:[],chain:{rows:3,ok:true},settled:0,registered:3,
  drills:{source:"live",attempts:3,detected_count:3,rate:1}};
test("验收单在规则、开封版本、正式演练齐备后才判定，十档按实数导出", () => {
  const data = {rule:card,replay:[score],live,opening:{result:score,model_version:"版本甲",matches_selection:true}};
  assert.match(acceptance(data), /按已保存的验收线：通过/);
  assert.match(acceptance(data), /70% 至 80% \| 4 \| 70% \| 75%/);
  for (const changed of [{opening:null},{opening:{result:score,matches_selection:false}},
    {live:{...live,drills:{...live.drills,source:"replay"}}}]) {
    assert.match(acceptance({...data,...changed}),/暂不能判定/);
  }
  assert.match(ruleText(card),/复核行业/);
  assert.match(ruleText(card),/15:00/);
  assert.equal(pct(null),"—"); assert.equal(pct(0),"0%"); assert.equal(gain(.1,0),null);
});
test("清单带实际选择、误报、差值方向和手算结果", () => {
  const result = auditText({report:{run_id:4,original:.03,clean:.20,delta:.17,n:18}},
    {picked:["B","D"],found:1,planted:3,false_alarms:1},
    {pairs:2,named_accuracy:1,masked_accuracy:.5,gap_pp:50},{eta:1,routes:[{label:"历史平均",old:.3,loss:.2,new:.32}]});
  for (const term of ["1 / 3","误报 1","B、D","0.17","2 对","32%","50"])
    assert.ok(result.includes(term));
});
