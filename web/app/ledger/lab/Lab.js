"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import RunJson from "../../../components/lab/RunJson";
import { Card, DataTable, ErrorNote, Field, Stat, StatGrid, Tag } from "../../../components/ui";
import { api } from "../../../lib/client";
import { compareRuns, priceFor, runListCny } from "../../../lib/cost";
import { formatMs, formatNumber, formatTime, formatUsd } from "../../../lib/format";

export const FIELD_LABELS = {
  first_plan_date: "首次预案日", stage: "阶段", purpose: "用途", funding_source: "资金来源",
  amount_lower: "金额下限", amount_upper: "金额上限", price_cap: "价格上限", repurchased_amount: "已回购金额",
};
const show = value => value == null ? <span className="muted">空</span> : Array.isArray(value) ? value.join("；") : String(value);

function StatusTag({ run }) {
  if (run.status === "ok") return <Tag tone="good">{run.http_status || 200} 成功</Tag>;
  if (run.status === "unavailable") return <Tag tone="warn">没发出去</Tag>;
  return <Tag tone="bad">{run.http_status || "—"} {run.status === "rate_limited" ? (run.http_status === 422 ? "预算用完" : "限流") : run.status === "timeout" ? "超时" : "失败"}</Tag>;
}

export default function Lab({ config, pricing, versions, recent, dictionaries, initialAnnouncement, initialBatch }) {
  const usable = versions.filter(item => !item.placeholder);
  const [announcement, setAnnouncement] = useState(initialAnnouncement);
  const [title, setTitle] = useState("");
  const [version, setVersion] = useState(usable[0]?.version || "ref");
  const [dictionary, setDictionary] = useState("");
  const [route, setRoute] = useState("buyback");
  const [thinking, setThinking] = useState(false);
  const [temperature, setTemperature] = useState("");
  const [stream, setStream] = useState(true);
  const [count, setCount] = useState(3);
  const [batch, setBatch] = useState(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [openRun, setOpenRun] = useState(null);
  const [history, setHistory] = useState(recent);

  useEffect(() => {
    if (initialBatch) api(`/lab/batches/${initialBatch}`).then(setBatch, failure => setError(failure.message));
  }, [initialBatch]);

  async function pick() {
    setError("");
    try {
      const item = await api("/lab/random-announcement");
      setAnnouncement(item.announcement_id);
      setTitle(`${item.security_name}：${item.title}`);
    } catch (failure) { setError(failure.message); }
  }

  async function start() {
    setError(""); setNotice(""); setOpenRun(null);
    setBusy("准备中…");
    try {
      const body = { kind: "repeat", announcement_id: announcement.trim(), n: Number(count) || 3, prompt_version: version, route, thinking, stream,
        temperature: temperature === "" ? null : Number(temperature), dictionary_version: dictionary || null };
      let current = await api("/lab/batches", { method: "POST", body });
      setBatch(current);
      setTitle(current.params.title || "");
      for (let seq = 1; seq <= current.params.n; seq += 1) {
        setBusy(`第 ${seq} / ${current.params.n} 次调用中…`);
        await api(`/lab/batches/${current.id}/runs`, { method: "POST", body: { seq } });
        current = await api(`/lab/batches/${current.id}`);
        setBatch(current);
      }
      setHistory((await api("/lab/batches?kind=repeat&limit=8")).items);
    } catch (failure) { setError(failure.message); } finally { setBusy(""); }
  }

  async function record() {
    setError(""); setNotice("");
    try {
      const result = await api(`/lab/batches/${batch.id}/record`, { method: "POST" });
      setNotice(`已登记 ${result.recorded.length} 个效果数字（第 1 课）：${result.recorded.map(item => item.metric).join("、")}。首页的效果数字里能看到。`);
    } catch (failure) { setError(failure.message); }
  }

  const price = batch ? priceFor(pricing, batch.params.route, batch.runs.find(run => run.model)?.model) : null;
  const summary = batch?.summary;
  const consistency = summary?.consistency;
  const okRuns = batch ? batch.runs.filter(run => run.status === "ok") : [];
  const compared = batch ? compareRuns(batch.runs, price, pricing) : null;
  const columns = [
    { key: "seq", title: "第几次", width: "4rem" },
    { key: "status", title: "状态码", render: run => <><StatusTag run={run} />{run.error && <small>{run.error}</small>}</> },
    { key: "input_tokens", title: "输入 token", align: "right", render: run => <>{formatNumber(run.input_tokens, 0)}{run.cached_tokens > 0 && <small>其中命中缓存 {formatNumber(run.cached_tokens, 0)}</small>}</> },
    { key: "output_tokens", title: "输出 token", align: "right", render: run => formatNumber(run.output_tokens, 0) },
    { key: "reasoning_tokens", title: "其中思考", align: "right", render: run => formatNumber(run.reasoning_tokens, 0) },
    { key: "ttft_ms", title: "首字延迟", align: "right", render: run => run.streamed ? formatMs(run.ttft_ms) : <span className="muted">非流式量不到</span> },
    { key: "total_ms", title: "总耗时", align: "right", render: run => formatMs(run.total_ms) },
    { key: "cost_usd", title: "网关记的费用", align: "right", render: run => run.cost_usd == null ? "—"
      : <>{formatUsd(run.cost_usd)}<small>折 ¥{formatNumber(Number(run.cost_usd) * pricing.usd_cny, 5)}</small></> },
    { key: "list", title: "按标价自己算", align: "right", render: run => { const cny = runListCny(run, price, pricing); return cny == null ? "—" : `¥${formatNumber(cny, 5)}`; } },
    { key: "verified", title: "程序核对", render: run => run.verified == null ? "—" : run.verified ? <Tag tone="good">全部通过</Tag> : <Tag tone="warn">{Object.keys(run.problems || {}).length} 处不过</Tag> },
    { key: "actions", title: "", render: run => <span style={{ whiteSpace: "nowrap" }}>
      <button type="button" className="button small" onClick={() => setOpenRun(openRun === run.id ? null : run.id)}>{openRun === run.id ? "收起 JSON" : "看 JSON"}</button>{" "}
      {run.trace_id && <a className="button small ghost" href={`${config.phoenix_url}/redirects/traces/${run.trace_id}`} target="_blank" rel="noreferrer">在追踪里看</a>}</span> },
  ];

  return <>
    <Card title="选一份公告，定开关" note="思考、路由、温度各改一样再跑一组，和上一组对比，就能看到差别。">
      <div className="filters">
        <Field label="公告编号" hint={title || "要有原件的回购公告"}><input value={announcement} onChange={event => { setAnnouncement(event.target.value); setTitle(""); }} placeholder="如 1221778728" size={14} /></Field>
        <div className="filter-actions"><button type="button" className="button" onClick={pick} disabled={!!busy}>随机挑一份</button></div>
        <Field label="提示词版本"><select value={version} onChange={event => setVersion(event.target.value)}>
          {versions.map(item => <option key={item.version} value={item.version} disabled={item.placeholder}>{item.version}{item.placeholder ? "（还没写）" : ""}</option>)}</select></Field>
        {dictionaries.length > 0 && <Field label="字段字典"><select value={dictionary} onChange={event => setDictionary(event.target.value)}>
          <option value="">跟提示词走</option>{dictionaries.map(item => <option key={item.version} value={item.version}>{item.version}</option>)}</select></Field>}
        <Field label="换路由（模型）"><select value={route} onChange={event => setRoute(event.target.value)}>
          {config.routes.map(item => <option key={item.route} value={item.route}>{item.label}</option>)}</select></Field>
        <Field label="思考"><select value={thinking ? "on" : "off"} onChange={event => setThinking(event.target.value === "on")}>
          <option value="off">关</option><option value="on">开</option></select></Field>
        <Field label="温度" hint="留空用模型默认"><input type="number" min="0" max="2" step="0.1" value={temperature} onChange={event => setTemperature(event.target.value)} style={{ width: "5rem" }} /></Field>
        <Field label="返回方式" hint="流式才量得到首字延迟"><select value={stream ? "stream" : "whole"} onChange={event => setStream(event.target.value === "stream")}>
          <option value="stream">流式</option><option value="whole">一次返回</option></select></Field>
        <Field label="连跑几次"><input type="number" min="1" max="10" value={count} onChange={event => setCount(event.target.value)} style={{ width: "4rem" }} /></Field>
        <div className="filter-actions"><button type="button" className="button primary" onClick={start} disabled={!!busy || !announcement.trim()}>{busy || `连跑 ${count} 次`}</button></div>
      </div>
      {error && <ErrorNote>{error}</ErrorNote>}
    </Card>

    {batch && <Card title={`这一组：${batch.params.title || batch.params.announcement_id}`}
      note={`提示词 ${batch.params.prompt_version} · 路由 ${batch.params.route} · 思考${batch.params.thinking ? "开" : "关"} · 温度 ${batch.params.temperature ?? "默认"} · ${batch.params.stream ? "流式" : "一次返回"} · ${formatTime(batch.created_at)}`}
      actions={<><Link className="button small ghost" href={`/events/${encodeURIComponent(batch.params.announcement_id)}`}>看这份原件</Link>
        <Link className="button small ghost" href={`/ledger/cost?batch=${batch.id}`}>带入成本测算</Link>
        <button type="button" className="button small" onClick={record} disabled={!!busy || okRuns.length === 0}>登记为第 1 课的效果数字</button></>}>
      <StatGrid>
        <Stat label={`${consistency?.compared_runs || 0} 次字段完全一致`} value={consistency?.same == null ? null : `${consistency.same} / ${consistency.total}`}
          tone={consistency?.same == null ? "" : consistency.same === consistency.total ? "good" : "warn"} hint={consistency?.ratio == null ? "至少两次成功才能比" : `比例 ${formatNumber(consistency.ratio * 100, 1)}%`} />
        <Stat label="平均 token" value={summary.input_tokens == null ? null : `${formatNumber(summary.input_tokens, 0)} / ${formatNumber(summary.output_tokens, 0)}`} hint={`输入 / 输出，其中思考 ${formatNumber(summary.reasoning_tokens, 0)}`} />
        <Stat label="首字延迟（中位）" value={formatMs(summary.ttft_ms)} hint={`总耗时中位 ${formatMs(summary.total_ms)}`} />
        <Stat label="平均费用" value={formatUsd(summary.cost_usd)} hint={summary.cost_usd == null ? "网关记的美元数" : `网关记的，折 ¥${formatNumber(summary.cost_usd * pricing.usd_cny, 5)}`} />
      </StatGrid>
      {compared?.diffPct != null && <p className="card-note">核对：网关平均每次记 {formatUsd(compared.gatewayUsd)}，折 ¥{formatNumber(compared.gatewayCny, 5)}；按百炼标价自己算是 ¥{formatNumber(compared.listCny, 5)}；
        网关{compared.diffPct >= 0 ? "多记" : "少记"} {formatNumber(Math.abs(compared.diffPct), 0)}%。网关用它自带的美元单价表记账，不是百炼北京地域的人民币标价；钱以百炼账单为准。
        {compared.cached > 0 && ` 有 ${compared.cached} 次的输入命中了缓存（同样的开头刚发过），命中的部分两边都按缓存价算，所以这几次更便宜。`}单价和汇率（现在按 1 美元 = {pricing.usd_cny} 元）在“成本测算”里改。</p>}
      {notice && <div className="ok-note" role="status">{notice}</div>}
      <DataTable columns={columns} rows={batch.runs} rowKey="id" empty="还没有跑完的调用。" activeKey={openRun} />
      {openRun && <RunJson runId={openRun} onClose={() => setOpenRun(null)} />}
      {consistency && consistency.compared_runs >= 2 && <>
        <h3>逐字段比：几次抽出来的值</h3>
        <DataTable rowKey="field" rows={consistency.fields} columns={[
          { key: "field", title: "字段", render: item => FIELD_LABELS[item.field] || item.field },
          ...okRuns.map((run, index) => ({ key: `run${run.seq}`, title: `第 ${run.seq} 次`, render: item => <span className={item.same ? undefined : "differs"}>{show(item.values[index])}</span> })),
          { key: "same", title: "一致吗", render: item => item.same ? <Tag tone="good">一致</Tag> : <Tag tone="warn">不一致</Tag> },
        ]} />
      </>}
    </Card>}

    <Card title="最近几组" note="点开可以回看，也可以拿来对比思考开和关、不同路由、不同温度。">
      <DataTable rows={history} empty="还没有跑过。" onRowClick={item => api(`/lab/batches/${item.id}`).then(data => { setBatch(data); setOpenRun(null); setNotice(""); }, failure => setError(failure.message))}
        activeKey={batch?.id} columns={[
          { key: "created_at", title: "时间", render: item => formatTime(item.created_at) },
          { key: "title", title: "公告", render: item => item.params.title || item.params.announcement_id },
          { key: "settings", title: "开关", render: item => `${item.params.prompt_version} · ${item.params.route} · 思考${item.params.thinking ? "开" : "关"} · 温度 ${item.params.temperature ?? "默认"}` },
          { key: "runs", title: "跑了几次", align: "right", render: item => `${item.runs} / ${item.params.n}` },
        ]} />
    </Card>
  </>;
}
