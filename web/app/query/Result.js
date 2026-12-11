"use client";

import { Card, DataTable, EmptyState, ErrorNote, Stat, StatGrid } from "../../components/ui";
import { formatMs, formatNumber, formatUsd } from "../../lib/format";
import { resultBars } from "../../lib/query-pit";

const titles = {
  answer: "答案", missing_dates: "首次预案日未知", missing: "缺失条数", group_name: "分组", count: "数量", security_code: "证券代码",
  security_name: "证券简称", first_plan_date: "首次预案日", announcement_id: "公告编号",
  amount_lower: "金额下限（元）", amount_upper: "金额上限（元）", exchange: "交易所", stage: "阶段",
};

export default function Result({ turn }) {
  const d = turn?.decision;
  if (d?.decision !== "confirm") return null;
  const rows = d.rows ?? [];
  const bars = resultBars(rows);
  const columns = Object.keys(rows[0] || {}).map((key, i) => ({
    key, title: titles[key] || (/[^\x00-\x7f]/.test(key) ? key : `结果列 ${i + 1}`),
    render: row => row[key] == null ? "未披露" : String(row[key]),
  }));
  return <Card title="查询结果" note={turn.question}>
    {d.error ? <ErrorNote>{d.error}</ErrorNote> : <>
      <StatGrid>
        {rows.length === 1 && "answer" in rows[0] && <Stat label="答案" value={rows[0].answer ?? "未披露"} />}
        <Stat label="课堂出卡耗时" value={formatMs(turn.total_ms)} />
        <Stat label="查询耗时" value={formatMs(d.exec_ms)} />
        <Stat label="课堂本次模型费用" value={formatUsd(turn.cost_usd)} hint={turn.cost_usd == null ? "网关未返回金额" : "美元"} />
      </StatGrid>
      {d.grade && <p>标准答案核对　数字{d.grade.answer_ok ? "相符" : "不符"}，口径{d.grade.card_ok ? "相符" : "不符"}。</p>}
      {turn.preparation && <p>本题首次使用课前草稿。课前生成耗时 {formatMs(turn.preparation.total_ms)}，课前费用 {formatUsd(turn.preparation.cost_usd)}。</p>}
      <DataTable rows={rows} rowKey={row => rows.indexOf(row)} columns={columns} empty="这个范围内没有结果" />
      {d.details?.length > 0 && <details><summary>抽查计入的明细（{d.details.length} 条）</summary>
        <DataTable rows={d.details} rowKey="announcement_id" columns={[
          { key: "announcement_id", title: "来源公告", render: r => <a href={`/events/${encodeURIComponent(r.announcement_id)}`}>{r.announcement_id}</a> },
          ...Object.keys(d.details[0]).filter(k => k !== "announcement_id").map(k => ({ key: k, title: { ...titles, title: "公告标题" }[k] || "取数依据" })),
        ]} /></details>}
      {d.truncated && <small>行数达到上限。请缩小样本范围后重问。</small>}
      {bars.length ? <figure className="lesson-bars"><figcaption>答案分布{bars.length < rows.length ? "（只画有数值的前 20 行）" : ""}</figcaption>
        {bars.map((bar, i) => <div key={i}><span>{bar.label}</span>
          <span className="lesson-bar-track"><i style={{ width: `${bar.width}%` }} /></span>
          <b>{formatNumber(bar.value, 6)}</b></div>)}</figure> :
        rows.length > 0 && <EmptyState>本次结果没有可绘图的数值</EmptyState>}
    </>}
  </Card>;
}
