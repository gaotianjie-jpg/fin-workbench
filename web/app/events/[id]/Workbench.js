"use client";

import Link from "next/link";
import { useState } from "react";
import { Card, DataTable, ErrorNote, Field, PdfPanel, Stat, StatGrid, Tag, Verdict } from "../../../components/ui";
import { api } from "../../../lib/client";
import { amountRange, FIELDS, formatYuan, MONEY } from "../../../lib/buyback";
import { formatDate, formatMs, formatNumber, formatUsd, plainText } from "../../../lib/format";

const ROUTES = [["buyback", "千问（主力）"], ["buyback-deepseek", "DeepSeek（第二家）"]];

// 核验页的主体：左边选提示词版本和模型抽字段，逐个字段判对错；右边是原件，点字段翻到原句。
// events 是这份公告已经入库的抽取结果（新的在前），round 是它所在那一轮回购的各个版本。
export default function Workbench({ announcementId, canExtract, versions, initialTarget = null,
  dictionaries = [], bindings = {}, events = [], round = [] }) {
  const usable = versions.filter(item => !item.placeholder);
  const [version, setVersion] = useState(usable[0]?.version || "v1");
  const [route, setRoute] = useState(ROUTES[0][0]);
  const [dictionary, setDictionary] = useState(""); // 空 = 跟提示词走
  const [fresh, setFresh] = useState(null);
  // 还没点抽取时，先把库里最新的一行摆出来，字段照样能点、能判对错。
  const kept = events[0] ? { fields: Object.fromEntries(FIELDS.map(([name]) => [name, events[0][name]])), evidence: events[0].evidence,
    prompt_version: events[0].prompt_version, model: events[0].model, dictionary_version: events[0].dictionary_version, kept: events[0] } : null;
  const result = fresh || kept;
  const setResult = setFresh;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [target, setTarget] = useState(initialTarget);
  const [field, setField] = useState(null);

  async function extract() {
    setBusy(true);
    setError("");
    try {
      const query = new URLSearchParams({ prompt_version: version, route, report: "true" });
      if (dictionary) query.set("dictionary_version", dictionary);
      setResult(await api(`/announcements/${encodeURIComponent(announcementId)}/extract?${query}`, { method: "POST" }));
      setTarget(null);
      setField(null);
    } catch (failure) {
      setError(failure.message);
    } finally {
      setBusy(false);
    }
  }

  // 模型返回什么形状都先变成文字再显示，页面不会因为一个怪值整页报错。
  const shown = (name, value) => value == null ? <span className="muted">未披露</span>
    : MONEY.has(name) ? formatNumber(value, 4) : plainText(value);
  const stored = result?.stored || null;
  const differs = new Set(stored?.differs || []);
  const rows = result ? FIELDS.map(([name, label]) => ({
    name, label, value: result.fields?.[name], evidence: result.evidence?.[name], stored: stored?.fields?.[name],
  })) : [];
  const columns = [
    { key: "label", title: "字段", width: "8.5rem" },
    { key: "value", title: result?.kept ? "入库值" : "本次抽取值", render: row => shown(row.name, row.value) },
    // 同一公告、提示词版本、模型此前已入库时，这次的值不会写进去：把库里的另列一栏，不一样的标出来。
    ...(stored ? [{ key: "stored", title: "库里已有的值", render: row => <>
      {shown(row.name, row.stored)}{differs.has(row.name) && <small><Tag tone="warn">与本次不一致</Tag></small>}</> }] : []),
    { key: "source", title: "原文 / 页码", render: row => row.evidence && typeof row.evidence === "object"
      ? <>{Array.isArray(row.evidence.value) ? row.evidence.value.join("；") : plainText(row.evidence.value) ?? "—"}<small>第 {plainText(row.evidence.page) ?? "?"} 页{row.evidence.aligned ? " · 已对回原文写法" : ""}</small></> : "—" },
    { key: "check", title: "程序核对", width: "9rem", render: row => !row.evidence || typeof row.evidence !== "object" ? "—"
      : row.evidence.verified === true ? <Tag tone="good">通过</Tag>
      : <><Tag tone="bad">不通过</Tag><small>{plainText(row.evidence.reason)}</small></> },
    { key: "verdict", title: "你的判定", width: "6.5rem", render: row => <Verdict objectType="buyback_event_field"
      objectId={announcementId} field={row.name}
      context={{ prompt_version: result.prompt_version, model: result.model, value: plainText(row.value) }} /> },
  ];

  return <div className="split">
    <div className="split-left">
      <Card title="抽取回购字段" note="选提示词版本和模型，点抽取。点表里任一行，右边翻到原句所在的页并标黄。"
        actions={<><Link className="button small ghost" href={`/ledger/lab?announcement=${encodeURIComponent(announcementId)}`}>连跑 3 次（实验页）</Link>
          <Link className="button small ghost" href="/prompts/buyback_extract">编辑提示词</Link></>}>
        {canExtract ? <div className="filters">
          <Field label="提示词版本"><select value={version} onChange={event => setVersion(event.target.value)}>
            {versions.map(item => <option key={item.version} value={item.version}>{item.version}{item.placeholder ? "（还没写）" : ""}</option>)}
          </select></Field>
          <Field label="模型"><select value={route} onChange={event => setRoute(event.target.value)}>
            {ROUTES.map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></Field>
          {dictionaries.length > 0 && <Field label="字段字典"><select value={dictionary} onChange={event => setDictionary(event.target.value)}>
            <option value="">跟提示词走（{bindings[version] || "v0"}）</option>
            {dictionaries.map(item => <option key={item.version} value={item.version}>{item.version}</option>)}</select></Field>}
          <div className="filter-actions"><button type="button" className="button primary" disabled={busy} onClick={extract}>
            {busy ? "抽取中，约 10 秒…" : "抽取"}</button></div>
        </div> : <p>这份公告不在回购主题里，或证券代码待核实，暂不抽取。右边可以照常看原件。</p>}
        {error && <ErrorNote>{error}</ErrorNote>}
        {result?.kept && <p className="card-note">下面是库里已有的抽取结果（事件行号 {result.kept.id} · 提示词 {result.prompt_version} · {result.model} · 字典 {result.dictionary_version}）。要重新抽，点上面的“抽取”。</p>}
        {result?.kept && <DataTable columns={columns.filter(column => column.key !== "stored")} rows={rows} rowKey="name" activeKey={field}
          onRowClick={row => {
            if (Number.isInteger(row.evidence?.page)) {
              setField(row.name);
              setTarget({ page: row.evidence.page, quote: plainText(row.evidence.quote) || "" });
            }
          }} />}
        {result && !result.kept && <>
          <StatGrid>
            <Stat label="程序核对" value={result.verified ? "全部通过" : `${Object.keys(result.problems || {}).length + (result.errors || []).length} 处不通过`}
              tone={result.verified ? "good" : "bad"} hint={result.inserted ? `已入库，事件行号 ${result.inserted_id}`
                : stored ? `此前已入库（事件行号 ${stored.id}），这次没有写入`
                : result.save_error ? plainText(result.save_error) : "未入库"} />
            <Stat label="本次费用" value={formatUsd(result.usage.cost_usd)} hint={`输入 ${result.usage.input_tokens} · 输出 ${result.usage.output_tokens} token`} />
            <Stat label="耗时" value={formatMs(result.usage.total_ms)} hint={`${result.model || "实际模型未知"} · 字典 ${result.dictionary_version || "v0"}`} />
          </StatGrid>
          {(result.errors || []).map(text => <ErrorNote key={plainText(text)}>{plainText(text)}</ErrorNote>)}
          {stored && differs.size > 0 && <ErrorNote>库里已有的值和这次抽出来的有 {differs.size} 个字段不一样。入库的记录只增不改，这次的值没有写进去；下表两栏分开列出。</ErrorNote>}
          {stored && differs.size === 0 && <p className="muted">这次抽出来的值和库里已有的一致。</p>}
          <DataTable columns={columns} rows={rows} rowKey="name" activeKey={field}
            onRowClick={row => {
              if (Number.isInteger(row.evidence?.page)) {
                setField(row.name);
                setTarget({ ...row.evidence, value: plainText(row.evidence.value), quote: plainText(row.evidence.quote) || "" });
              }
            }} />
        </>}
      </Card>
      {round.length > 0 && <Card title="同一轮回购的各个版本" note={`同一轮按“证券代码 + 首次预案日（${formatDate(round[0].first_plan_date)}）”认，从早到晚排。点标题看那一份。`}>
        <DataTable rowKey="announcement_id" rows={round} activeKey={announcementId} columns={[
          { key: "published_at", title: "挂网日期", width: "6.5rem", render: item => formatDate(item.published_at) },
          { key: "stage", title: "阶段", width: "6rem", render: item => item.stage || "—" },
          { key: "title", title: "公告", render: item => item.announcement_id === announcementId ? <b>{item.title}（本份）</b>
            : <Link href={`/events/${encodeURIComponent(item.announcement_id)}`}>{item.title}</Link> },
          { key: "amount", title: "方案金额", render: item => amountRange(item.amount_lower, item.amount_upper) },
          { key: "repurchased_amount", title: "已回购", render: item => formatYuan(item.repurchased_amount) },
        ]} />
      </Card>}
      {events.length > 0 && round.length === 0 && <p className="muted">这份公告没抽出首次预案日，暂时串不进任何一轮回购。</p>}
    </div>
    <div className="split-right">
      <PdfPanel announcementId={announcementId} target={target} />
    </div>
  </div>;
}
