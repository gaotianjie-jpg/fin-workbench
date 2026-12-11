// 成本测算的纯计算：单价是人民币每百万 token，网关记的是美元。浏览器和测试都用这一份。

export function priceFor(pricing, route, model) {
  const models = pricing?.models || [];
  const bare = (model || "").split("/").pop();
  return models.find(item => item.model === bare) || models.find(item => (item.routes || []).includes(route)) || null;
}

// 按标价自己算一次调用的钱（元）。思考的 token 已经含在输出里，不另算。
// cached 是输入里命中缓存的 token 数，这部分按输入价的 cacheRate 成算（缺省两成）。
export function listCostCny(price, inputTokens, outputTokens, cached = 0, cacheRate = 0.2) {
  if (!price || inputTokens == null || outputTokens == null) return null;
  const hit = Math.min(Number(cached) || 0, Number(inputTokens));
  const input = (Number(inputTokens) - hit) * Number(price.input) + hit * Number(price.input) * Number(cacheRate);
  return (input + Number(outputTokens) * Number(price.output)) / 1e6;
}

const runListCny = (run, price, pricing) => listCostCny(price, run.input_tokens, run.output_tokens, run.cached_tokens, pricing?.cache_rate ?? 0.2);

// 网关记的美元折成人民币，再和按标价算的比：正数表示网关记多了。
export function compareCost(gatewayUsd, listCny, usdCny) {
  if (gatewayUsd == null || listCny == null || !usdCny) return null;
  const gatewayCny = Number(gatewayUsd) * Number(usdCny);
  return { gatewayCny, listCny, diffCny: gatewayCny - listCny, diffPct: listCny > 0 ? (gatewayCny / listCny - 1) * 100 : null };
}

// 把成功的几次逐次按标价复算（命中缓存的部分按缓存价），和网关记的比。
// 返回 { runs, cached, gatewayUsd, listCny, gatewayCny, diffPct }；没有可比的返回 null。
export function compareRuns(runs, price, pricing) {
  const ok = (runs || []).filter(run => run.status === "ok" && run.cost_usd != null && run.input_tokens != null);
  if (ok.length === 0 || !price) return null;
  const gatewayUsd = ok.reduce((sum, run) => sum + Number(run.cost_usd), 0) / ok.length;
  const listCny = ok.reduce((sum, run) => sum + runListCny(run, price, pricing), 0) / ok.length;
  return { runs: ok.length, cached: ok.filter(run => run.cached_tokens > 0).length, gatewayUsd, ...compareCost(gatewayUsd, listCny, pricing.usd_cny) };
}

export { runListCny };

// 一年的账：每种份数 × 每种每份用量。cases: [{ label, input, output }]
export function annualRows(price, volumes, cases) {
  const rows = [];
  for (const volume of volumes || []) {
    for (const item of cases || []) {
      const each = listCostCny(price, item.input, item.output);
      rows.push({ volume: volume.label, count: Number(volume.count), usage: item.label,
        each, yearly: each == null ? null : each * Number(volume.count) });
    }
  }
  return rows;
}

const yuan = (value, digits = 2) => value == null || !Number.isFinite(Number(value)) ? "【课上填】"
  : Number(value).toLocaleString("zh-CN", { minimumFractionDigits: digits, maximumFractionDigits: digits });
const plain = value => value == null ? "【课上填】" : String(value);
const seconds = value => value == null ? "—" : (Number(value) / 1000).toFixed(1);

// 导出课表"交出什么"那张测算表。系统量得到的直接填，量不到的留【课上填】。
// data: { date, pricing, price, batch, burst, appKey, cases, rows }
export function costSheetMarkdown({ date, pricing, price, batch, burst, appKey, rows }) {
  const params = batch?.params || {};
  const summary = batch?.summary || {};
  const runs = (batch?.runs || []).filter(run => run.status === "ok");
  const lines = [];
  lines.push("# 单次调用的成本和延迟测算", "");
  lines.push(`测算日期：${date}　测算人：【课上填：姓名】　系统版本：【课上填】`, "");
  lines.push("## 一、测算口径", "");
  lines.push("- 任务：回购公告字段抽取，一次调用读一整份公告。");
  lines.push(`- 模型：网关路由 ${plain(params.route)}，实际模型 ${plain(runs[0]?.model)}；思考：${batch ? (params.thinking ? "开" : "关") : "【课上填】"}；温度：${params.temperature ?? "模型默认"}。`);
  lines.push(`- 样本：公告编号 ${plain(params.announcement_id)}（${plain(params.title)}）；同一份连跑 ${plain(params.n)} 次，提示词版本 ${plain(params.prompt_version)}。`);
  lines.push(`- 单价来源：${pricing.source}（${pricing.priced_on} 查）。${price ? `${price.model} 输入每百万 token ${price.input} 元、输出 ${price.output} 元。` : ""}`);
  lines.push(`- 费用两列：网关按自己的单价表记的美元数；按百炼标价用实测 token 数复算的人民币数。汇率按 1 美元 = ${pricing.usd_cny} 元。`, "");
  lines.push("## 二、单次实测", "");
  lines.push("| 次数 | 输入 token | 输出 token | 其中思考 | 首字延迟（秒） | 总耗时（秒） | 网关记账（美元） | 按标价复算（元） |", "|---|---|---|---|---|---|---|---|");
  for (const run of runs) {
    lines.push(`| ${run.seq} | ${run.input_tokens} | ${run.output_tokens} | ${run.reasoning_tokens ?? "—"} | ${seconds(run.ttft_ms)} | ${seconds(run.total_ms)} | ${run.cost_usd ?? "—"} | ${yuan(runListCny(run, price, pricing), 5)} |`);
  }
  if (runs.length === 0) lines.push("| 【课上填】 | | | | | | | |");
  else lines.push(`| 平均 | ${Math.round(summary.input_tokens)} | ${Math.round(summary.output_tokens)} | ${summary.reasoning_tokens == null ? "—" : Math.round(summary.reasoning_tokens)} | ${seconds(summary.ttft_ms)}（中位） | ${seconds(summary.total_ms)}（中位） | ${summary.cost_usd} | ${yuan(runs.reduce((sum, run) => sum + runListCny(run, price, pricing), 0) / runs.length, 5)} |`);
  const consistency = summary.consistency;
  lines.push("");
  if (consistency?.same != null) {
    const differing = consistency.fields.filter(item => !item.same);
    lines.push(`${consistency.compared_runs} 次字段完全一致：${consistency.same}/${consistency.total}。不一致的字段：${differing.length === 0 ? "无" : differing.map(item => `${item.field}（${item.values.map(value => value == null ? "空" : JSON.stringify(value)).join(" / ")}）`).join("；")}。`);
  } else lines.push("字段完全一致：【课上填】。");
  const compared = compareRuns(batch?.runs, price, pricing);
  if (compared?.cached > 0) lines.push("", `其中 ${compared.cached} 次的输入命中了缓存（同样的开头刚发过），命中的部分网关按缓存价记；复算时这部分也按输入价的 ${pricing.cache_rate ?? 0.2} 成算。`);
  if (compared?.diffPct != null) lines.push("", `网关记账和标价复算的差：网关平均每次记 ${Number(compared.gatewayUsd.toFixed(7))} 美元，折 ${yuan(compared.gatewayCny, 5)} 元；按标价复算 ${yuan(compared.listCny, 5)} 元；网关${compared.diffPct >= 0 ? "多记" : "少记"} ${Math.abs(compared.diffPct).toFixed(0)}%。原因：网关用的是它自带的美元单价表，不是百炼北京地域的人民币标价；钱以百炼账单为准。`);
  lines.push("", "## 三、推算一年", "", "单份费用 = 输入 token × 输入单价 + 输出 token × 输出单价。", "");
  lines.push("| 口径 | 年份数 | 每份用量 | 单份费用（元） | 一年合计（元） |", "|---|---|---|---|---|");
  for (const row of rows || []) lines.push(`| ${row.volume} | ${row.count.toLocaleString("zh-CN")} | ${row.usage} | ${yuan(row.each, 5)} | ${yuan(row.yearly, 0)} |`);
  lines.push("", (pricing.volumes || []).map(item => `${item.label}：${item.note}`).join("；") + "。");
  lines.push("一年的账按不命中缓存算，是上限。全市场全读那几行，单份 token 数用回购公告代替，实际会偏低：定期报告比回购公告长得多。");
  lines.push("系统实际走的口径：【课上填：例如只读回购、思考关】。", "");
  lines.push("## 四、两道花费上限", "", "| 位置 | 设了什么 | 值 | 到了之后 |", "|---|---|---|---|");
  lines.push("| 百炼控制台 | 月度消费限额 | 【课上填】 | 【课上填：只提醒 / 停止调用】 |");
  lines.push("| 百炼控制台 | 告警阈值 | 【课上填】 | 短信或邮件提醒 |");
  lines.push(`| 网关，应用密钥 | 花费上限 | ${appKey?.max_budget == null ? "【课上填】" : `${appKey.max_budget} 美元（${appKey.budget_duration === "1d" ? "每天清零" : appKey.budget_duration === "30d" ? "每月清零" : appKey.budget_duration || "不清零"}）`} | 网关直接拒绝（状态码 422，budget_exceeded），不再发往百炼 |`);
  lines.push(`| 网关，应用密钥 | 每分钟请求数 | ${appKey?.rpm_limit ?? "【课上填】"} | 超出的请求回 429（throttling_error） |`, "");
  lines.push("## 五、限流演练", "");
  if (burst?.runs?.length) {
    lines.push(`连发 ${burst.runs.length} 次：`, "", "| 第几次 | 状态码 | 返回的说明 |", "|---|---|---|");
    for (const run of burst.runs) lines.push(`| ${run.seq} | ${run.http_status ?? "—"} | ${run.status === "ok" ? "成功" : (run.error || "").replaceAll("|", "\\|")} |`);
  } else lines.push("【课上填：把每分钟请求数临时设为 3，连发 5 次，记下每次的状态码】");
  lines.push("", "演练后恢复为每分钟【课上填】次。", "", "## 六、结论", "");
  lines.push("1. 【课上填：单份多少钱、多少秒，思考占输出的比例】", "2. 【课上填：只读标题带回购的公告一年多少钱】", "3. 【课上填：一致率和不一致的字段怎么处理】");
  return lines.join("\n") + "\n";
}
