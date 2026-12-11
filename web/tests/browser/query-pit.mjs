// 使用宿主机现有的 Playwright 和 Chromium 对两个真实课程页面做交互验收。
// 运行前准备课前数据，指定 PLAYWRIGHT_PATH 和 CHROME_PATH。仅允许本任务的开发端口。
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { readFile } from "node:fs/promises";
import path from "node:path";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_PATH || "playwright-core");
const browser = await chromium.launch({
  executablePath: process.env.CHROME_PATH,
  headless: true,
  args: ["--disable-background-networking", "--disable-component-update", "--disable-sync",
    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"],
});
const context = await browser.newContext({ acceptDownloads: true, locale: "zh-CN" });
const base = "http://127.0.0.1:3103";
await context.route("**/*", route => new URL(route.request().url()).origin === base ? route.continue() : route.abort());
const page = await context.newPage();
page.setDefaultTimeout(60_000);
const button = name => page.getByRole("button", { name, exact: true });
async function clickAndRead(name, path) {
  console.log("点击", name);
  const [response] = await Promise.all([
    page.waitForResponse(r => (r.url().includes("/api") && r.url().split("?")[0].endsWith(path)) && r.request().method() === "POST"),
    button(name).click(),
  ]);
  assert.ok(response.ok(), `${path} ${response.status()} ${response.ok() ? "" : await response.text()}`);
  return response.json();
}
async function download(name, heading) {
  const [file] = await Promise.all([page.waitForEvent("download"), button(name).click()]);
  const content = await readFile(await file.path(), "utf8");
  assert.ok(content.includes(heading));
  if (process.env.LESSON_DOWNLOAD_DIR) {
    await file.saveAs(path.join(process.env.LESSON_DOWNLOAD_DIR, path.basename(file.suggestedFilename())));
  }
  return content;
}
async function date(value) {
  await Promise.all([page.waitForNavigation({ waitUntil: "domcontentloaded" }), page.getByLabel("历史时点回放").fill(value)]);
  await page.waitForFunction(day => document.cookie.includes("wb_asof=" + day), value);
  await page.waitForLoadState("domcontentloaded");
}
async function now() {
  const reset = button("回到现在").first();
  if (await reset.count()) {
    await Promise.all([page.waitForNavigation({ waitUntil: "domcontentloaded" }), reset.click()]);
    await reset.waitFor({ state: "detached" });
    if (new URL(page.url()).pathname === "/pit") await page.waitForSelector(".card tbody tr");
  }
}
async function checkProof(row) {
  const proofLink = row.getByRole("link", { name: /第 \d+ 页原句/ });
  const proofTab = await context.newPage();
  // 在新标签打开页面上实际给出的核验链接，保留当前回放和选择。
  const sourceUrl = new URL(await proofLink.getAttribute("href"), base);
  await proofTab.goto(sourceUrl.href);
  await proofTab.getByRole("heading", { name: "同一轮回购的各个版本" }).waitFor();
  const sourceId = sourceUrl.pathname.split("/").at(-1);
  assert.ok((await row.innerText()).includes(sourceId), "证据链接属于当前行");
  const history = await proofTab.request.get(base + "/api/buyback/announcements/" + sourceId + "/events");
  assert.ok(history.ok());
  const { events } = await history.json();
  const event = events.find(row => String(row.id) === sourceUrl.searchParams.get("event"));
  const evidence = event?.evidence?.[sourceUrl.searchParams.get("field")];
  assert.ok(Number.isSafeInteger(evidence?.quote_start), "课堂原件有已核对的精确位置");
  const pagesResponse = await proofTab.request.get(base + "/api/announcements/" + sourceId + "/pages");
  assert.ok(pagesResponse.ok());
  const { pages } = await pagesResponse.json();
  const original = pages[evidence.page - 1].text;
  assert.equal(original.slice(evidence.quote_start, evidence.quote_end), evidence.quote);
  assert.equal(original.slice(evidence.value_start, evidence.value_end), evidence.value);
  const excerpt = proofTab.getByLabel("核对原句和字段值");
  await excerpt.waitFor();
  assert.equal(await excerpt.textContent(), evidence.quote);
  assert.equal(await excerpt.locator("mark").textContent(), evidence.value);
  await proofTab.waitForSelector(".pdf-mark, .pdf-miss");
  const boxes = await proofTab.locator(".pdf-mark").count();
  if (!boxes) {
    assert.match(await proofTab.locator(".pdf-miss").innerText(), /无法将已核对的位置映射到 PDF 文字层/);
  }
  console.log("原件核验", sourceId, "第", evidence.page, "页，引句与值的位置正确；画布黄框", boxes);
  await proofTab.close();
  return sourceId;
}
async function pit() {
  await page.goto(base + "/events");
  await page.getByRole("link", { name: "更正前后回放" }).click();
  const select = page.getByLabel("选择一轮回购");
  await select.waitFor();
  const values = await select.locator("option").evaluateAll(opts => opts.map(o => o.value));
  assert.ok(values.length >= 3, "至少三个有原件的更正案例");
  const checked = new Set();
  for (const id of values.slice(0, 3)) {
    await select.selectOption(id);
    await page.waitForFunction(id => Array.from(document.querySelectorAll(".card tbody tr")).some(tr => tr.textContent.includes(id)), id);
    const before = page.getByRole("button", { name: /拨到更正前一天/ });
    const after = await page.getByRole("button", { name: /拨到更正后一天/ }).textContent();
    const day = after.match(/\d{4}-\d\d-\d\d/)[0];
    await Promise.all([page.waitForNavigation({ waitUntil: "domcontentloaded" }), before.click()]);
    await page.getByText("此时读到第", { exact: false }).waitFor();
    await page.getByRole("link", { name: /第 \d+ 页原句/ }).first().waitFor();
    const lastRow = page.locator(".card").first().locator("tbody tr").last();
    const old = await lastRow.innerText();
    checked.add(await checkProof(lastRow));
    await date(day);
    await page.waitForFunction(() => document.querySelector(".card tbody tr:last-child")?.innerText.includes("原句"));
    assert.ok(old.includes(id), "更正前读到所选原公告");
    const latest = await lastRow.innerText();
    checked.add(await checkProof(lastRow));
    assert.notEqual(old, latest);
    console.log("更正回放", id, day, old, latest);
    await now();
  }
  assert.equal(checked.size, 6, "三条修订链的六份不同原件全部打开");
  const score = await clickAndRead("重算并登记更正前后读对比例", "/pit/score");
  assert.equal(score.before.percent, 100); assert.equal(score.after.percent, 100);
  console.log("更正比例", score);
  await Promise.all([page.waitForNavigation({ waitUntil: "domcontentloaded" }), button("拨到埋点日期").click()]);
  await page.waitForSelector(".card tbody tr");
  const probe = await clickAndRead("试着读未来", "/pit/future");
  assert.equal(probe.visible, 0); assert.equal(probe.total, 10); assert.equal(probe.unfiltered, 10);
  assert.equal(probe.by_announced_time, 4); assert.equal(probe.by_announcement, 8);
  console.log("未来试读", probe);
  await now();
  await page.getByLabel("公告编号", { exact: true }).fill(process.env.LESSON_ANNOUNCEMENT_ID || values[0]);
  await button("查看时间和原因").click();
  await page.getByText("可用时间怎么算", { exact: true }).waitFor();
  await button("计算零点占比和新旧差异").click();
  await page.getByText("本次覆盖", { exact: false }).waitFor();
  console.log("公告的四个时间及零点统计已显示");
  await clickAndRead("确认现行规则", "/pit/rules/confirm");
  const rules = await download("导出时点规则卡", "时点规则卡");
  assert.ok(rules.includes("15:00") && rules.includes("16:30"));
}
async function query() {
  await page.goto(base + "/query");
  await page.getByLabel("统计问题").fill("按挂网日期统计，2025 年各交易所各发布了几份回购公告？");
  await clickAndRead("生成口径卡", "/query/draft");
  await page.getByText("查看查询语句和逐句说明", { exact: true }).click();
  await page.getByText("SELECT ", { exact: false }).first().waitFor();
  const free = await clickAndRead("确认口径，执行查询", "/confirm");
  console.log("自由问", free.decision.rows, free.total_ms, free.cost_usd);
  await page.locator(".lesson-bars").waitFor();
  await page.getByText(/抽查计入的明细/).click();
  const detailLink = page.locator("details").getByRole("link").first();
  const detailPath = await detailLink.getAttribute("href");
  assert.ok(detailPath.startsWith("/events/"));
  const origin = await context.newPage();
  await origin.goto(base + detailPath);
  assert.equal(await origin.locator("main .error-note").count(), 0);
  await origin.close();
  const readOnly = await clickAndRead("试着修改公告标题", "/query/readonly");
  const immutable = await clickAndRead("用应用账号修改回购事件", "/query/immutable");
  assert.ok(readOnly.denied && immutable.denied);
  await button("依次开始十问").click();
  const edits = {
    2: ["dedup", "按证券代码加首次预案日统计轮次，同一轮只取截至时点最新的一份。"],
    3: ["sample", "统计轮次时排除阶段含终止的轮次，阶段未知保留。"],
    4: ["dedup", "同一轮仅取最新阶段，最新阶段含进展的才计入。"],
    5: ["sample", "只对有金额上限的轮次求上限的平均值。"],
    6: ["cutoff", "以可用时间在2025年内归年。"],
    7: ["nulls", "未披露下限单列条数，平均只用披露下限的轮次。"],
  };
  for (let no = 1; no <= 10; no++) {
    await page.getByRole("heading", { name: `第 ${no} 题 · 第 1 版口径卡` }).waitFor();
    if (no === 3) {
      await page.reload();
      await page.getByRole("heading", { name: "第 3 题 · 第 1 版口径卡" }).waitFor();
    }
    if (edits[no]) {
      const [field, comment] = edits[no];
      await page.getByLabel("要改哪一项").selectOption(field);
      await page.getByLabel("打回意见").fill(comment);
      await clickAndRead("打回并重写", "/reject");
      await page.getByRole("heading", { name: `第 ${no} 题 · 第 2 版口径卡` }).waitFor();
    }
    const turn = await clickAndRead("确认口径，执行查询", "/confirm");
    console.log("题目", no, turn.decision.rows, turn.decision.grade.answer_ok, turn.decision.grade.card_ok);
  }
  const data = await clickAndRead("重算并登记效果", "/metrics");
  assert.equal(data.summary.completed, 10); assert.equal(data.summary.found, data.summary.planted);
  assert.equal(data.summary.correct, 10); assert.equal(data.summary.planted, 6);
  console.log("十问", data.turns[0].quiz_run, JSON.stringify(data.summary));
  const sheet = await download("导出问数验收单", "回购事件智能问数验收单");
  assert.ok(sheet.includes("第 10 题") && sheet.includes("打回意见"));
  await startAnother(data.turns[0].quiz_run);
}
async function startAnother(completedRun) {
  assert.match(completedRun, /^[a-f0-9]{32}$/, "提供已演练完成的轮次编号");
  const key = "lesson-07:research:now";
  await page.goto(base + "/query");
  await page.evaluate(([key, run]) => localStorage.setItem(key, run), [key, completedRun]);
  await page.reload();
  await button("另起一轮十问").click();
  await page.getByRole("heading", { name: "第 1 题 · 第 1 版口径卡" }).waitFor();
  const changed = await page.evaluate(key => localStorage.getItem(key), key);
  assert.notEqual(changed, completedRun);
  console.log("另起一轮", completedRun, changed);
  await button("本课提示卡").click();
  for (const n of ["07", "08"]) {
    await page.getByLabel("第几课").selectOption(n);
    await page.locator("aside .markdown").getByRole("heading", { name: new RegExp("第 " + Number(n) + " 课") }).waitFor();
    console.log("提示卡", n);
  }
  await button("收起").click();
}
try {
  const lesson = process.argv[2] || "all";
  if (!["all", "07", "08", "resume"].includes(lesson)) throw new Error("请选择 07、08、all 或 resume");
  if (lesson === "resume") await startAnother(process.env.LESSON_COMPLETED_RUN);
  if (["08", "all"].includes(lesson)) await pit();
  if (["07", "all"].includes(lesson)) await query();
} catch (error) {
  console.error("中断页面", page.url(), await page.locator("main").innerText().catch(() => ""));
  throw error;
} finally {
  await browser.close();
}
