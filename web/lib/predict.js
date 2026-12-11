import { formatNumber, formatTime } from "./format.js";

export const num = value => formatNumber(value, 4);
export const pct = value => value == null ? "—" : formatNumber(Number(value) * 100, 2) + "%";
export const gain = (score, base) => score == null || !(base > 0) ? null : (base - score) / base;
export const pools = { first_plan: "每轮首次预案（标题近似）", all: "每份符合范围的回购公告" };
export const fixedRules = [
  "事件按目录可用时间进入系统。在可用时刻之后、第一个收盘之前登记，错过这次窗口就跳过。",
  "从事件可用时间之后的第一个交易日收盘价算起。可用时刻恰为 15:00 时取下一交易日的收盘价。登记 1、5、20 个交易日三个期限。",
  "个股用后复权收盘价，行业用登记时已知的申万一级行业及同期指数。个股收益严格大于行业收益记 1，持平或落后记 0。缺必要行情时等数据补齐。",
  "应用账号只能追加。校验从第 1 行逐行复算，首个对不上的行及其后缀失去可信前缀。每日结算后核链并复算，异常触发告警。",
  "每行只结算一次。历史回放另存；学员修订规则时追加新版本。",
];
export function ruleText(card) {
  return ["# 预测账本规则卡", "", card.id ? "规则版本 " + card.id : "建议值（尚未保存）",
    ...fixedRules.map((line, i) => (i + 1) + ". " + line),
    "登记范围：" + pools[card.choices.pool],
    "验收线：20 日封存段布里尔分数低于历史平均，校准偏差不超过 " + card.choices.calibration_limit_pp + " 个百分点，正式账本副本篡改查出率达到 100%。",
    "学员备注：" + (card.note || "无")].join("\n\n");
}
export function acceptance(data, check) {
  const rows = [];
  for (const [name, series] of [["历史回放·验证", data.replay], ["实时结算", data.live.scores]]) {
    for (const r of series || []) rows.push([name, r.horizon, r.n, num(r.model.brier), num(r.base.brier),
      pct(gain(r.model.brier, r.base.brier)), pct(r.model.ece), pct(r.base.ece)].join(" | "));
  }
  const line = data.live.chain, d = data.live.drills;
  const sealed = data.opening?.result;
  const model = sealed?.model, base = sealed?.base;
  const enough = data.rule.id && data.opening?.matches_selection !== false && model?.n > 0 && base?.n > 0 && d.source === "live" && d.attempts > 0;
  const pass = enough && model.brier < base.brier && model.ece * 100 <= data.rule.choices.calibration_limit_pp && d.rate === 1 && line.ok;
  return ["# 预测模型验收单", "", "目标：回购后跑赢行业。逻辑回归与事前历史平均逐条配对。布里尔分数是概率减实际结果的平方再取平均，越低越好。",
    "来源 | 期限 | 样本 | 模型分 | 基准分 | 相对改进 | 模型校准偏差 | 基准校准偏差",
    "--- | --- | --- | --- | --- | --- | --- | ---", ...rows,
    "", "历史回放 20 日校准（验证段）",
    "概率档 | 样本数 | 平均报出 | 实际跑赢", "--- | --- | --- | ---",
    ...(data.replay.find(r=>r.horizon===20)?.model.bins || []).map(b=>[pct(b.low)+" 至 "+pct(b.high),b.n,pct(b.forecast),pct(b.actual)].join(" | ")),
    "", "当前回放版本：" + (data.replay.find(r=>r.horizon===20)?.version || "尚未训练"),
    "当时开封的模型：" + (data.opening?.model_version || "尚未开封"),
    "20 日封存段：" + (model ? "样本 " + model.n + "，模型 " + num(model.brier) + "，基准 " + num(base.brier) + "，校准偏差 " + pct(model.ece) : "待开封"),
    "实时登记 " + data.live.registered + " 条，已结算 " + data.live.settled + " 条。",
    "核链：" + (line.rows ? (line.ok ? "全链一致" : "首处异常在第 " + line.first_broken + " 行") : "暂无登记"),
    "篡改演练：" + (d.source === "live" ? "实时账本副本" : "回放教学副本") + "，查出 " + d.detected_count + " / " + d.attempts + "，" + pct(d.rate),
    "结算复算：" + (check ? "已查 " + check.checked + " 条，差异 " + check.mismatches.length + " 条" : "本次未复算"),
    "按已保存的验收线：" + (enough ? (pass ? "通过" : "未通过") : "资料未齐，暂不能判定"),
    "", ruleText(data.rule)].join("\n");
}
export function download(name, source) {
  const url = URL.createObjectURL(new Blob([source], { type: "text/markdown;charset=utf-8" }));
  const a = document.createElement("a");
  a.href = url; a.download = name; a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
export function auditText(data, audit, memory, weight) {
  const r = data.report, split = data.split;
  return ["# 回测审查清单", "审查对象：" + (r ? "回购报告 #" + r.run_id : "尚未装载"),
    "1. 核对公告可用时间、抽取版本、行情 16:30 可用时刻。",
    "2. 比对样本池与登记时行业。核对停牌、退市及缺行情数量。",
    "3. 按时间分段，空出 20 个交易日。确认每笔训练标签在预测前已揭晓。",
    "4. 标准化和历史平均限于训练段。查看试验记录和一次性开封状态。",
    "5. 比较同一批公告原名、隐名的正确率，并与三次重复的波动比较。",
    "6. 在同一验证集比较原分数、错开一天、打乱标签与历史平均。",
    "7. 只用已结算的三路配对样本调权，核对归一化和每周变动上限。",
    split ? "开发 " + split.train_start + " 至 " + split.train_end + "；验证 " + split.tune_start + " 至 " + split.tune_end + "；封存 " + split.sealed_start + " 至 " + split.sealed_end : "等待三段切分",
    "开封：" + (data.opening ? formatTime(data.opening.opened_at) : "未开"),
    audit ? "已选条款：" + (audit.picked || []).join("、") + "；找出 " + audit.found + " / " + audit.planted + "，误报 " + audit.false_alarms : "尚未提交审查",
    r ? "同批验证样本 " + r.n + "；原报告 " + num(r.original) + "，修正 " + num(r.clean) + "，布里尔分数变化（修正减原报告）" + num(r.delta) : "尚无对照成绩",
    data.checks ? "破坏性检验：原成绩 "+num(data.checks.original)+"，特征晚一天 "+num(data.checks.delayed)+"，打乱标签 "+num(data.checks.shuffled)+"，历史平均 "+num(data.checks.base) : "尚未运行破坏性检验",
    "隐名对照：" + (memory?.pairs ?? 0) + " 对；原名正确率 " + pct(memory?.named_accuracy) + "，隐名正确率 " + pct(memory?.masked_accuracy) + "。",
    "配对正确率差（百分点）：" + num(memory?.gap_pp) + "；截止日 " + (memory?.cutoff || "待核实") + "；截止前后两组差值 " + num(memory?.before?.gap_pp) + "、" + num(memory?.after?.gap_pp) + "。",
    "调权：η = " + num(weight?.eta) + "。", ...(weight?.routes || []).map(row =>
      row.label + "，旧权重 " + pct(row.old) + "，误差 " + num(row.loss) + "，新权重 " + pct(row.new))].join("\n\n");
}
