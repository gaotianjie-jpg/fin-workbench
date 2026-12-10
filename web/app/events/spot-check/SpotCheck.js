"use client";

import { useEffect, useState } from "react";
import { Card, DataTable, ErrorNote, Field, PdfPanel, Stat, StatGrid, Tag, Verdict } from "../../../components/ui";
import { api } from "../../../lib/client";
import { FIELDS, MONEY } from "../../../lib/buyback";
import { formatMs, formatNumber, formatTime, formatUsd, plainText } from "../../../lib/format";

const ROUTES = [["buyback", "千问（主力）"], ["buyback-deepseek", "DeepSeek（第二家）"]];
const percent = (part, whole) => whole ? `${formatNumber(100 * part / whole, 1)}%` : null;

export default function SpotCheck({ versions, bindings, recent, initialBatch }) {
  const usable = versions.filter(item => !item.placeholder);
  const [version, setVersion] = useState(usable[0]?.version || "v1");
  const [route, setRoute] = useState("buyback");
  const [batch, setBatch] = useState(null);
  const [verdicts, setVerdicts] = useState({});
  const [selected, setSelected] = useState(null); // 第几份（seq）
  const [target, setTarget] = useState(null);
  const [field, setField] = useState(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [history, setHistory] = useState(recent);

  function show(data) {
    setBatch(data);
    setVerdicts(data.verdicts || {});
  }
  async function open(id) {
    setError(""); setNotice("");
    try {
      const data = await api(`/lab/batches/${id}`);
      show(data);
      setSelected(data.runs[0]?.seq ?? null);
      setTarget(null); setField(null);
    } catch (failure) { setError(failure.message); }
  }
  useEffect(() => { if (initialBatch) open(initialBatch); }, [initialBatch]); // eslint-disable-line react-hooks/exhaustive-deps

  async function start() {
    setError(""); setNotice(""); setTarget(null); setField(null);
    setBusy("正在随机抽 10 份…");
    try {
      let current = await api("/lab/batches", { method: "POST", body: { kind: "spot", n: 10, prompt_version: version, route, thinking: false, stream: true, save: true } });
      show(current);
      setSelected(null);
      for (let seq = 1; seq <= current.params.n; seq += 1) {
        setBusy(`正在抽第 ${seq} / ${current.params.n} 份，每份约 10 秒…`);
        await api(`/lab/batches/${current.id}/runs`, { method: "POST", body: { seq } });
        current = await api(`/lab/batches/${current.id}`);
        show(current);
        if (seq === 1) setSelected(1);
      }
      setHistory((await api("/lab/batches?kind=spot&limit=8")).items);
    } catch (failure) { setError(failure.message); } finally { setBusy(""); }
  }

  async function record() {
    setError(""); setNotice("");
    try {
      const result = await api(`/lab/batches/${batch.id}/record`, { method: "POST" });
      setNotice(`已登记 ${result.recorded.length} 个效果数字（第 2 课）：${result.recorded.map(item => `${item.metric} ${item.value}${item.unit}`).join("，")}。`);
    } catch (failure) { setError(failure.message); }
  }

  const runs = batch?.runs || [];
  const ok = runs.filter(run => run.status === "ok");
  const run = runs.find(item => item.seq === selected) || null;
  // 判定在本页点了就算，不用等刷新。
  const judged = ok.flatMap(item => Object.values(verdicts[String(item.id)] || {}));
  const right = judged.filter(verdict => verdict === "right").length;
  const cells = ok.length * FIELDS.length;
  const summary = batch?.summary;
  const judgedOf = item => Object.keys(verdicts[String(item.id)] || {}).length;

  const rows = run?.status === "ok" ? FIELDS.map(([name, label]) => ({ name, label, value: run.fields?.[name], evidence: run.evidence?.[name] })) : [];
  const columns = [
    { key: "label", title: "字段", width: "8.5rem" },
    { key: "value", title: "抽出来的值", render: row => row.value == null ? <span className="muted">空（原文没写）</span> : MONEY.has(row.name) ? formatNumber(row.value, 4) : plainText(row.value) },
    { key: "source", title: "原文 / 页码", render: row => row.evidence && typeof row.evidence === "object"
      ? <>{Array.isArray(row.evidence.value) ? row.evidence.value.join("；") : plainText(row.evidence.value) ?? "—"}<small>第 {plainText(row.evidence.page) ?? "?"} 页</small></> : "—" },
    { key: "check", title: "程序核对", width: "8rem", render: row => !row.evidence || typeof row.evidence !== "object" ? "—"
      : row.evidence.verified === true ? <Tag tone="good">通过</Tag> : <><Tag tone="bad">不通过</Tag><small>{plainText(row.evidence.reason)}</small></> },
    { key: "verdict", title: "你的判定", width: "6.5rem", render: row => <Verdict key={`${run.id}-${row.name}`} objectType="buyback_run_field" objectId={run.id} field={row.name}
      initial={verdicts[String(run.id)]?.[row.name] || null}
      context={{ batch: batch.id, announcement_id: run.announcement_id, prompt_version: run.prompt_version, dictionary_version: run.dictionary_version, model: run.model, value: plainText(row.value) }}
      onChange={verdict => setVerdicts(current => ({ ...current, [String(run.id)]: { ...(current[String(run.id)] || {}), [row.name]: verdict } }))} /> },
  ];

  return <>
    <Card title="第一步：抽 10 份" note={`用哪版提示词抽。字典跟提示词走（${version} 配的是 ${bindings[version] || "v0"}）。核对全过的会入库，事件雷达里就能查到。`}>
      <div className="filters">
        <Field label="提示词版本"><select value={version} onChange={event => setVersion(event.target.value)}>
          {versions.map(item => <option key={item.version} value={item.version} disabled={item.placeholder}>{item.version}{item.placeholder ? "（还没写）" : ""}</option>)}</select></Field>
        <Field label="模型"><select value={route} onChange={event => setRoute(event.target.value)}>
          {ROUTES.map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></Field>
        <div className="filter-actions"><button type="button" className="button primary" onClick={start} disabled={!!busy}>{busy || "随机抽 10 份并逐份抽取"}</button></div>
        {history.length > 0 && <Field label="接着看以前的一次"><select value={batch?.id || ""} onChange={event => event.target.value && open(event.target.value)}>
          <option value="">选一次…</option>{history.map(item => <option key={item.id} value={item.id}>{formatTime(item.created_at)} · {item.params.prompt_version} · {item.runs}/{item.params.n} 份</option>)}</select></Field>}
      </div>
      {error && <ErrorNote>{error}</ErrorNote>}
    </Card>

    {batch && <Card title="第三步：看汇总" note={`提示词 ${batch.params.prompt_version} · ${batch.params.route} · ${formatTime(batch.created_at)}`}
      actions={<button type="button" className="button small primary" onClick={record} disabled={!!busy || ok.length === 0}>登记为第 2 课的效果数字</button>}>
      <StatGrid>
        <Stat label="原句核对通过率" value={percent(summary.verified, ok.length)} hint={`${summary.verified} / ${ok.length} 份所有字段都过了程序核对`} tone={ok.length && summary.verified === ok.length ? "good" : ""} />
        <Stat label="字段对的比例" value={percent(right, judged.length)} hint={`你判了 ${judged.length} / ${cells} 格，对 ${right} 格、错 ${judged.length - right} 格`} tone={judged.length && right === judged.length ? "good" : judged.length ? "warn" : ""} />
        <Stat label="单份耗时" value={summary.total_ms_avg == null ? null : formatMs(summary.total_ms_avg)} hint={`抽成 ${ok.length} / ${runs.length} 份`} />
        <Stat label="单份费用" value={formatUsd(summary.cost_usd)} hint={summary.input_tokens == null ? "" : `平均输入 ${formatNumber(summary.input_tokens, 0)} · 输出 ${formatNumber(summary.output_tokens, 0)} token`} />
      </StatGrid>
      <p className="card-note">程序核对管“没编”（原句在原文里、值在原句或选项里）；你的判定管“抄对了地方”。两个数合起来才是这版提示词的成色。{judged.length < cells && ok.length > 0 ? ` 还有 ${cells - judged.length} 格没判。` : ""}</p>
      {notice && <div className="ok-note" role="status">{notice}</div>}
    </Card>}

    {batch && <div className="split">
      <div className="split-left">
        <Card title="第二步：逐份逐格判对错" note="点一份，再点表里任一行，右边翻到原句所在的页并标黄。">
          <ul className="spot-list">{batch.params.announcement_ids.map((id, index) => {
            const item = runs.find(one => one.seq === index + 1);
            return <li key={id} className={selected === index + 1 ? "active" : undefined}>
              <button type="button" disabled={!item} onClick={() => { setSelected(index + 1); setTarget(null); setField(null); }}>
                {index + 1}. {batch.params.titles?.[id] || id}{" "}
                {!item ? <Tag>等待中</Tag> : item.status !== "ok" ? <Tag tone="bad">没抽成</Tag>
                  : <>{item.verified ? <Tag tone="good">核对通过</Tag> : <Tag tone="warn">{Object.keys(item.problems || {}).length} 处核对不过</Tag>}{" "}
                    <Tag tone={judgedOf(item) === FIELDS.length ? "good" : "neutral"}>已判 {judgedOf(item)} / {FIELDS.length}</Tag></>}
              </button></li>;
          })}</ul>
          {run && run.status !== "ok" && <ErrorNote>这一份没抽成：{run.error}</ErrorNote>}
          {run?.status === "ok" && <DataTable columns={columns} rows={rows} rowKey="name" activeKey={field}
            onRowClick={row => { if (Number.isInteger(row.evidence?.page)) { setField(row.name); setTarget({ page: row.evidence.page, quote: plainText(row.evidence.quote) || "" }); } }} />}
        </Card>
      </div>
      <div className="split-right">
        {run ? <PdfPanel key={run.announcement_id} announcementId={run.announcement_id} target={target} /> : <Card><p className="muted">抽完第一份，这里显示原件。</p></Card>}
      </div>
    </div>}
  </>;
}
