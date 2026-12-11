"use client";

import { useEffect, useMemo, useState } from "react";
import { Card, DataTable, ErrorNote, Field } from "../../../components/ui";
import { api } from "../../../lib/client";
import { annualRows, costSheetMarkdown, listCostCny, priceFor } from "../../../lib/cost";
import { formatNumber, formatTime } from "../../../lib/format";

const today = () => new Date(Date.now() + 8 * 3600 * 1000).toISOString().slice(0, 10);
const describe = item => `${formatTime(item.created_at)} · ${item.params.route} · 思考${item.params.thinking ? "开" : "关"} · ${item.params.title || item.params.announcement_id}`;

export default function Cost({ initialPricing, recent, latestBurst, appKey, initialBatch }) {
  const [pricing, setPricing] = useState(initialPricing);
  const [model, setModel] = useState(initialPricing.models[0]?.model || "");
  // 每份用量两行：思考关、思考开。缺省是合并方案估的输入 4,400，输出待实测。
  const [cases, setCases] = useState([{ label: "思考关", input: 4400, output: "" }, { label: "思考开", input: 4400, output: "" }]);
  const [batchId, setBatchId] = useState(initialBatch);
  const [batch, setBatch] = useState(null);
  const [burst, setBurst] = useState(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [dirty, setDirty] = useState(false);

  useEffect(() => {
    if (latestBurst) api(`/lab/batches/${latestBurst}`).then(setBurst, () => {});
  }, [latestBurst]);

  useEffect(() => {
    if (!batchId) { setBatch(null); return; }
    api(`/lab/batches/${batchId}`).then(data => {
      setBatch(data);
      const summary = data.summary;
      if (summary.input_tokens == null) return;
      const label = data.params.thinking ? "思考开" : "思考关";
      setCases(current => current.map(item => item.label === label
        ? { ...item, input: Math.round(summary.input_tokens), output: Math.round(summary.output_tokens), from: data.id } : item));
      const matched = priceFor(pricing, data.params.route, data.runs.find(run => run.model)?.model);
      if (matched) setModel(matched.model);
    }, failure => setError(failure.message));
  }, [batchId]); // eslint-disable-line react-hooks/exhaustive-deps

  const price = pricing.models.find(item => item.model === model) || null;
  const filled = cases.filter(item => item.input !== "" && item.output !== "");
  const rows = useMemo(() => annualRows(price, pricing.volumes, filled), [price, pricing.volumes, filled]);
  const sheet = useMemo(() => costSheetMarkdown({ date: today(), pricing, price, batch, burst, appKey, rows }), [pricing, price, batch, burst, appKey, rows]);

  function patch(change) { setPricing({ ...pricing, ...change }); setDirty(true); setNotice(""); }
  function patchModel(index, change) { patch({ models: pricing.models.map((item, at) => at === index ? { ...item, ...change } : item) }); }
  function patchVolume(index, change) { patch({ volumes: pricing.volumes.map((item, at) => at === index ? { ...item, ...change } : item) }); }
  function patchCase(index, change) { setCases(cases.map((item, at) => at === index ? { ...item, ...change, from: undefined } : item)); }

  async function save() {
    setError(""); setNotice("");
    try {
      setPricing({ ...await api("/lab/pricing", { method: "POST", body: pricing }), saved_at: new Date().toISOString() });
      setDirty(false);
      setNotice("单价表和汇率已保存，实验页的“按标价自己算”也用这一份。");
    } catch (failure) { setError(failure.message); }
  }

  function download() {
    const url = URL.createObjectURL(new Blob([sheet], { type: "text/markdown;charset=utf-8" }));
    const link = Object.assign(document.createElement("a"), { href: url, download: `单次调用成本和延迟测算-${today()}.md` });
    link.click();
    URL.revokeObjectURL(url);
  }

  return <>
    <Card title="第一步：每份公告用多少 token" note="从实验页实测的一组里带入（思考开和关各带一组），也可以直接改数。"
      actions={<select value={batchId} onChange={event => setBatchId(event.target.value)} aria-label="带入哪一组实验">
        <option value="">带入一组实验的实测数…</option>{recent.map(item => <option key={item.id} value={item.id}>{describe(item)}</option>)}</select>}>
      <DataTable rowKey="label" rows={cases} columns={[
        { key: "label", title: "情形" },
        { key: "input", title: "每份输入 token", align: "right", render: item => <input className="cell-input" type="number" min="0" value={item.input} onChange={event => patchCase(cases.indexOf(item), { input: event.target.value })} aria-label={`${item.label}输入 token`} /> },
        { key: "output", title: "每份输出 token（含思考）", align: "right", render: item => <input className="cell-input" type="number" min="0" value={item.output} placeholder="待实测" onChange={event => patchCase(cases.indexOf(item), { output: event.target.value })} aria-label={`${item.label}输出 token`} /> },
        { key: "each", title: "单份费用（元）", align: "right", render: item => { const cny = item.output === "" ? null : listCostCny(price, item.input, item.output); return cny == null ? "—" : formatNumber(cny, 5); } },
        { key: "from", title: "来源", render: item => item.from ? "实验页实测" : item.output === "" ? <span className="muted">去实验页跑一组再带入</span> : "手填" },
      ]} />
    </Card>

    <Card title="第二步：单价和汇率" note={`${pricing.source}。币种：人民币，每百万 token。取价日期 ${pricing.priced_on}。网关记的是美元，折人民币用下面的汇率。都可以改。`}
      actions={<button type="button" className="button small primary" onClick={save} disabled={!dirty}>保存单价和汇率</button>}>
      <div className="inline-form">
        <Field label="1 美元 = 多少元" hint="示例值，按当天汇率改"><input className="cell-input" type="number" step="0.01" value={pricing.usd_cny} onChange={event => patch({ usd_cny: event.target.value })} /></Field>
        <Field label="命中缓存的输入按几成算" hint="0.2 = 输入价的两成"><input className="cell-input" type="number" step="0.05" min="0" max="1" value={pricing.cache_rate ?? 0.2} onChange={event => patch({ cache_rate: event.target.value })} /></Field>
        <Field label="取价日期"><input type="date" value={pricing.priced_on} onChange={event => patch({ priced_on: event.target.value })} /></Field>
        <Field label="算账用哪款模型"><select value={model} onChange={event => setModel(event.target.value)}>
          {pricing.models.map(item => <option key={item.model} value={item.model}>{item.model}</option>)}</select></Field>
      </div>
      <DataTable rowKey="model" rows={pricing.models} activeKey={model} columns={[
        { key: "model", title: "模型", render: item => <>{item.model}<small>网关路由：{(item.routes || []).join("、")}</small></> },
        { key: "input", title: "输入（元 / 百万 token）", align: "right", render: item => <input className="cell-input" type="number" step="0.1" min="0" value={item.input} onChange={event => patchModel(pricing.models.indexOf(item), { input: event.target.value })} aria-label={`${item.model} 输入单价`} /> },
        { key: "output", title: "输出（元 / 百万 token）", align: "right", render: item => <input className="cell-input" type="number" step="0.1" min="0" value={item.output} onChange={event => patchModel(pricing.models.indexOf(item), { output: event.target.value })} aria-label={`${item.model} 输出单价`} /> },
        { key: "note", title: "说明", render: item => item.note || "—" },
        { key: "yearly", title: `按这款算，${pricing.volumes.at(-1)?.label || ""}一年（元）`, align: "right", render: item => filled.length === 0 ? "—"
          : filled.map(usage => `${usage.label} ${formatNumber(listCostCny(item, usage.input, usage.output) * Number(pricing.volumes.at(-1)?.count || 0), 0)}`).join(" / ") },
      ]} />
      {notice && <div className="ok-note" role="status">{notice}</div>}
      {error && <ErrorNote>{error}</ErrorNote>}
    </Card>

    <Card title="第三步：一年的账" note={`用 ${model} 的标价。份数可以改。`}>
      <div className="inline-form">{pricing.volumes.map((item, index) =>
        <Field key={index} label={`${item.label}：一年多少份`} hint={item.note}><input className="cell-input" style={{ width: "8rem" }} type="number" min="1" value={item.count} onChange={event => patchVolume(index, { count: event.target.value })} /></Field>)}</div>
      <DataTable rowKey={row => `${row.volume}/${row.usage}`} rows={rows} empty="先在第一步把每份的输出 token 填上（从实验页带入）。" columns={[
        { key: "volume", title: "口径" }, { key: "count", title: "一年份数", align: "right", render: row => formatNumber(row.count, 0) },
        { key: "usage", title: "每份用量" },
        { key: "each", title: "单份费用（元）", align: "right", render: row => formatNumber(row.each, 5) },
        { key: "yearly", title: "一年合计（元）", align: "right", render: row => <b>{formatNumber(row.yearly, 0)}</b> },
        { key: "usd", title: "折美元", align: "right", render: row => "$" + formatNumber(row.yearly / pricing.usd_cny, 0) },
      ]} />
    </Card>

    <Card title="第四步：导出测算表" note="这就是这一课要交的文件。系统量得到的已经填好，【课上填】的地方是要你拍板或在百炼控制台看的。"
      actions={<><button type="button" className="button small" onClick={() => navigator.clipboard.writeText(sheet).then(() => setNotice("已复制到剪贴板。"))}>复制</button>
        <button type="button" className="button small primary" onClick={download}>下载 Markdown</button></>}>
      <textarea className="sheet" readOnly value={sheet} aria-label="测算表 Markdown" />
    </Card>
  </>;
}
