import { DataTable, Stat, StatGrid, Tag } from "../../../components/ui";
import { formatMs, formatNumber, formatUsd } from "../../../lib/format";
import { percent, points, routeName } from "./format";

const FIELD_LABELS = {
  first_plan_date: "首次预案日", stage: "阶段", purpose: "用途", funding_source: "资金来源",
  amount_lower: "金额下限", amount_upper: "金额上限", price_cap: "价格上限", repurchased_amount: "已回购金额",
};

function fieldRows(part) {
  if (!part) return [];
  return [...Object.keys(FIELD_LABELS).filter(field => part.fields[field]).map(field => ({ field, label: FIELD_LABELS[field], ...part.fields[field] })),
    { field: "总体", label: "总体", ...part.overall }];
}

function FieldTable({ title, part }) {
  return <div><h3>{title}{part ? `（${part.docs} 份）` : ""}</h3>
    <DataTable rowKey="field" rows={fieldRows(part)} empty="这一份考题还没有成绩。" columns={[
      { key: "label", title: "字段", render: row => row.field === "总体" ? <strong>总体</strong> : row.label },
      { key: "precision", title: "抽得准", align: "right", render: row => percent(row.precision) },
      { key: "recall", title: "抽得全", align: "right", render: row => percent(row.recall) },
      { key: "f1", title: "F1", align: "right", render: row => <strong>{percent(row.f1)}</strong> },
      { key: "tp", title: "对", align: "right" }, { key: "fp", title: "填错", align: "right" },
      { key: "fn", title: "漏抽", align: "right" },
    ]} /></div>;
}

// 一张成绩单：质量、金银差距、速度、成本四样，加逐字段的分数。服务端和客户端组件都能用。
export function Scorecard({ card, explain, usdCny }) {
  if (!card) return null;
  const { gold, silver, timing, levels } = card;
  const yuan = value => value == null || !usdCny ? "" : `约 ${formatNumber(value * usdCny, value * usdCny < 1 ? 4 : 0)} 元`;
  return <>
    <p className="plain-note">成绩单 #{card.id} · 提示词 <strong>{card.prompt_version}</strong> · {routeName(card.route, card.thinking)} · 实际模型 {card.model || "未知"}
      {card.label ? ` · ${card.label}` : ""}</p>
    <StatGrid>
      <Stat label="金标 F1（对外以它为准）" value={percent(gold?.overall.f1)} hint={gold ? `${gold.docs} 份；抽得准 ${percent(gold.overall.precision)}，抽得全 ${percent(gold.overall.recall)}` : "金标还没核"} />
      <Stat label="银标 F1（只看变化方向）" value={percent(silver?.overall.f1)} hint={silver ? `${silver.docs} 份；抽得准 ${percent(silver.overall.precision)}，抽得全 ${percent(silver.overall.recall)}` : "还没有银标"} />
      <Stat label="金标分减银标分" value={points(card.gap)} unit={card.gap == null ? "" : "个百分点"} hint="银标偏容易，通常是负数" />
      <Stat label="致命错误" value={levels.fatal} unit="条" tone={levels.fatal ? "bad" : "good"}
        hint={`严重 ${levels.serious} 条，一般 ${levels.minor} 条；加权错误分 ${card.weighted ?? "—"} / 百份`} />
      <Stat label="单份费用" value={formatUsd(timing.cost_per_doc_usd)} hint={`${yuan(timing.cost_per_doc_usd)}　${timing.cost_known}/${timing.docs} 份有费用数据`} />
      <Stat label="一年的账" value={formatUsd(card.yearly_cost_usd)} hint={`${yuan(card.yearly_cost_usd)}　按最近一年 ${formatNumber(card.yearly_docs, 0)} 份回购公告`} />
      <Stat label="首字延迟" value={formatMs(timing.ttft_ms_p50)} hint={`中位数；95 分位 ${formatMs(timing.ttft_ms_p95)}`} />
      <Stat label="总耗时" value={formatMs(timing.total_ms_p50)} hint={`中位数；95 分位 ${formatMs(timing.total_ms_p95)}；失败率 ${percent(timing.fail_rate)}`} />
    </StatGrid>
    {card.notes?.map(note => <div className="warn-note" key={note}>{note}</div>)}
    {explain && <p className="plain-note">{explain.precision}{explain.recall}{explain.f1}
      空着的格（答案空、模型也空）不计入；原句和页码不进 F1，另报核对通过率。</p>}
    <div className="split">
      <FieldTable title="金标逐字段" part={gold} />
      <FieldTable title="银标（日常那份）逐字段" part={silver} />
    </div>
    <p className="plain-note">程序核对（原句在不在原文、值在不在原句、金额写法）：
      金标整份通过 {percent(gold?.verify_rate)}、有值的格通过 {percent(gold?.cell_verify_rate)}；
      银标整份通过 {percent(silver?.verify_rate)}、有值的格通过 {percent(silver?.cell_verify_rate)}。
      {card.gold_complete === false && <Tag tone="warn">金标只核了 {card.gold_reviewed} 格</Tag>}</p>
  </>;
}
