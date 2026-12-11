import assert from "node:assert/strict";
import { test } from "node:test";
import { quizProgress, resultBars, rulesMarkdown, runKey } from "../lib/query-pit.js";

test("刷新后续做当前题，打回后保留新卡，只在确认后进入下一题", () => {
  const items = [{ no: 1 }, { no: 2 }];
  const oldCard = { quiz_no: 1, attempt: 1, decision: { decision: "reject" } };
  const newCard = { quiz_no: 1, attempt: 2, decision: null };
  assert.equal(quizProgress(items, []).next.no, 1);
  assert.equal(quizProgress(items, [newCard, oldCard]).turn, newCard);
  const confirmed = { ...newCard, decision: { decision: "confirm" } };
  assert.deepEqual(quizProgress(items, [confirmed]), { next: items[1], turn: undefined });
  assert.equal(quizProgress(items, [confirmed, { ...confirmed, quiz_no: 2 }]).next, null);
});

test("相同岗位与回放续做，更换岗位或回放日期后分开保存", () => {
  const current = runKey("research", "");
  assert.notEqual(current, runKey("compliance", ""));
  assert.notEqual(current, runKey("research", "2025-06-03"));
  assert.equal(current, runKey("research", ""));
});

test("答案图保留已知零、缺失不绘图、费用和缺数列不作答案", () => {
  assert.deepEqual(resultBars([{ answer: null, missing: 3 }]), []);
  assert.deepEqual(resultBars([{ group_name: "甲", answer: "0" }, { group_name: "乙", answer: "20" }]),
    [{ label: "甲", value: "0", width: 0 }, { label: "乙", value: "20", width: 100 }]);
  assert.deepEqual(resultBars([]), []);
});

test("下载规则卡写出本次确认的完整规则、时刻和版本", () => {
  const data = { rules: ["收盘分界为 15:00。", "日行情 16:30 可用。"], version: "一", confirmed_at: "2025-06-03T15:00:00+08:00" };
  const text = rulesMarkdown(data);
  for (const value of [data.confirmed_at, data.version, ...data.rules]) assert.ok(text.includes(value));
});
