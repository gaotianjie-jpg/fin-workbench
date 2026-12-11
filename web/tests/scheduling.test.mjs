import assert from "node:assert/strict";
import { test } from "node:test";
import { groupRuns, operationRequest } from "../lib/scheduling.js";

test("断网和恢复各发一次独立的选定日期任务，两遍和演练走后台操作", () => {
  for (const [action, mode] of [["run","outage"], ["run","archive"], ["idempotency","archive"],
    ["backup","archive"], ["restore-drill","archive"], ["backup-clean","archive"]]) {
    const request = operationRequest(action, "2026-11-16", mode, "08:00");
    assert.deepEqual(request.options.body, {day:"2026-11-16",mode,slot:"08:00"});
    assert.equal(request.path, action === "run" ? "/scheduling/runs" : "/scheduling/actions/"+action);
  }
});
test("同一天两个班次分开，详情保留每次重试和真实的跳过", () => {
  const log=(id,state,attempt)=>({id,day:"2026-11-16",run_id:"a",step:"catalog",state,attempt});
  const runs = groupRuns([{run_id:"a",state:"failed"},{run_id:"b",state:"queued"}],
    [log(2,"alert",4),log(1,"failed",1),{id:3,run_id:"c",step:"parse",state:"skipped"}]);
  assert.equal(runs.length,3);
  assert.deepEqual(runs.find(r=>r.run_id==="a").logs.map(r=>r.attempt),[4,1]);
  assert.equal(runs.find(r=>r.run_id==="c").state,"skipped");
});
