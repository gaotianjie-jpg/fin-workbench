"use client";

import Link from "next/link";
import { useState } from "react";
import { Card, DataTable, ErrorNote, Field, PdfPanel, Stat, StatGrid, Tag, Verdict } from "../../../components/ui";
import { api } from "../../../lib/client";
import { formatMs, formatNumber, formatUsd } from "../../../lib/format";

const FIELDS = [
  ["first_plan_date", "首次预案日"], ["stage", "阶段"], ["purpose", "用途"], ["funding_source", "资金来源"],
  ["amount_lower", "金额下限（元）"], ["amount_upper", "金额上限（元）"], ["price_cap", "价格上限（元/股）"],
  ["repurchased_amount", "已回购金额（元）"],
];
const MONEY = new Set(["amount_lower", "amount_upper", "price_cap", "repurchased_amount"]);
const ROUTES = [["buyback", "千问（主力）"], ["buyback-deepseek", "DeepSeek（第二家）"]];

// 核验页的主体：左边选提示词版本和模型抽字段，逐个字段判对错；右边是原件，点字段翻到原句。
export default function Workbench({ announcementId, canExtract, versions, initialTarget = null }) {
  const usable = versions.filter(item => !item.placeholder);
  const [version, setVersion] = useState(usable[0]?.version || "v1");
  const [route, setRoute] = useState(ROUTES[0][0]);
  const [result, setResult] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [target, setTarget] = useState(initialTarget);
  const [field, setField] = useState(null);

  async function extract() {
    setBusy(true);
    setError("");
    try {
      const query = new URLSearchParams({ prompt_version: version, route, report: "true" });
      setResult(await api(`/announcements/${encodeURIComponent(announcementId)}/extract?${query}`, { method: "POST" }));
      setTarget(null);
      setField(null);
    } catch (failure) {
      setError(failure.message);
    } finally {
      setBusy(false);
    }
  }

  const rows = result ? FIELDS.map(([name, label]) => ({ name, label, value: result.fields[name], evidence: result.evidence[name] })) : [];
  const columns = [
    { key: "label", title: "字段", width: "8.5rem" },
    { key: "value", title: "入库值", render: row => row.value == null ? <span className="muted">未披露</span>
      : MONEY.has(row.name) ? formatNumber(row.value, 4) : row.value },
    { key: "source", title: "原文 / 页码", render: row => row.evidence
      ? <>{row.evidence.value ?? "—"}<small>第 {row.evidence.page ?? "?"} 页{row.evidence.aligned ? " · 已对回原文写法" : ""}</small></> : "—" },
    { key: "check", title: "程序核对", width: "9rem", render: row => !row.evidence ? "—"
      : row.evidence.verified ? <Tag tone="good">通过</Tag> : <><Tag tone="bad">不通过</Tag><small>{row.evidence.reason}</small></> },
    { key: "verdict", title: "你的判定", width: "6.5rem", render: row => <Verdict objectType="buyback_event_field"
      objectId={announcementId} field={row.name}
      context={{ prompt_version: result.prompt_version, model: result.model, value: row.value }} /> },
  ];

  return <div className="split">
    <div className="split-left">
      <Card title="抽取回购字段" note="选提示词版本和模型，点抽取。点表里任一行，右边翻到原句所在的页并标黄。"
        actions={<Link className="button small ghost" href="/prompts/buyback_extract">编辑提示词</Link>}>
        {canExtract ? <div className="filters">
          <Field label="提示词版本"><select value={version} onChange={event => setVersion(event.target.value)}>
            {versions.map(item => <option key={item.version} value={item.version}>{item.version}{item.placeholder ? "（还没写）" : ""}</option>)}
          </select></Field>
          <Field label="模型"><select value={route} onChange={event => setRoute(event.target.value)}>
            {ROUTES.map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></Field>
          <div className="filter-actions"><button type="button" className="button primary" disabled={busy} onClick={extract}>
            {busy ? "抽取中，约 10 秒…" : "抽取"}</button></div>
        </div> : <p>这份公告不在回购主题里，或证券代码待核实，暂不抽取。右边可以照常看原件。</p>}
        {error && <ErrorNote>{error}</ErrorNote>}
        {result && <>
          <StatGrid>
            <Stat label="程序核对" value={result.verified ? "全部通过" : `${Object.keys(result.problems).length + result.errors.length} 处不通过`}
              tone={result.verified ? "good" : "bad"} hint={result.inserted ? `已入库，事件行号 ${result.inserted_id}` : result.verified ? "此前已入库，未重复写入" : "未入库"} />
            <Stat label="本次费用" value={formatUsd(result.usage.cost_usd)} hint={`输入 ${result.usage.input_tokens} · 输出 ${result.usage.output_tokens} token`} />
            <Stat label="耗时" value={formatMs(result.usage.total_ms)} hint={result.model} />
          </StatGrid>
          {result.errors.map(text => <ErrorNote key={text}>{text}</ErrorNote>)}
          <DataTable columns={columns} rows={rows} rowKey="name" activeKey={field}
            onRowClick={row => { if (row.evidence?.page) { setField(row.name); setTarget({ page: row.evidence.page, quote: row.evidence.quote }); } }} />
        </>}
      </Card>
    </div>
    <div className="split-right">
      <PdfPanel announcementId={announcementId} target={target} />
    </div>
  </div>;
}
