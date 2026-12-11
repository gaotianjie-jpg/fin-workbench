"use client";

import { useEffect, useState } from "react";
import { Button, Card, DataTable, ErrorNote, Field, Tag } from "../../../components/ui";
import { api } from "../../../lib/client";
import { formatMs, formatTime, formatUsd } from "../../../lib/format";
import { percent } from "../_components/format";
import { JobProgress, useJob } from "../_components/useJob";

const DIMS = ["effect", "cost", "latency", "stability"];

// 选型对比：勾候选、一键各跑几遍、出表；四个滑杆调权重重新排序；导出选型评估表。
export default function Panel({ options, initial }) {
  const versions = options.prompt_versions.map(item => item.version);
  const numbered = versions.filter(version => /^v\d+$/.test(version)).sort((a, b) => Number(a.slice(1)) - Number(b.slice(1)));
  const [version, setVersion] = useState(initial.selection?.params.prompt_version || numbered.at(-1) || versions[0]);
  const [picked, setPicked] = useState(() => new Set(initial.selection?.params.candidates || initial.candidates.map(item => item.key)));
  const [runs, setRuns] = useState(initial.selection?.params.runs ?? 3);
  const [silverLimit, setSilverLimit] = useState(initial.selection?.params.silver_limit ?? 50);
  const [fresh, setFresh] = useState(false);
  const [weights, setWeights] = useState(initial.default_weights);
  const [selection, setSelection] = useState(initial.selection);
  const [error, setError] = useState("");
  const [copied, setCopied] = useState(false);
  const job = useJob({ kind: "selection", onDone: () => load(weights) });

  async function load(next) {
    setError("");
    try {
      const query = new URLSearchParams(Object.entries(next).map(([key, value]) => [key, String(value)]));
      const found = await api(`/evals/selection?${query}`);
      setSelection(found.selection);
      setCopied(false);
    } catch (failure) { setError(failure.message); }
  }

  // 拖权重：稍等一下再去重新排序，不重跑模型。
  useEffect(() => {
    if (weights === initial.default_weights) return undefined;
    const timer = setTimeout(() => load(weights), 300);
    return () => clearTimeout(timer);
  }, [weights]); // eslint-disable-line react-hooks/exhaustive-deps

  function toggle(key) {
    setPicked(current => { const next = new Set(current); if (next.has(key)) next.delete(key); else next.add(key); return next; });
  }

  const result = selection?.result;
  const order = new Map((selection?.ranking?.ranking || []).map(item => [item.key, item]));
  const rows = result ? [...result.rows].sort((a, b) => (order.get(a.key)?.rank ?? 99) - (order.get(b.key)?.rank ?? 99)) : [];
  const estimates = job.started?.estimates;

  return <>
    <Card title="让候选模型各跑几遍" note="同一版提示词、同一批考题、同一个网关。金标每款跑几遍看分数稳不稳；银标只跑一遍。同一组候选、同样的遍数：上次没跑完的接着跑；跑完过的不再花钱，只按现在的答案重新算。勾上“重新真跑一遍”才从头再跑。">
      <div className="filters">
        <Field label="提示词版本"><select value={version} disabled={job.busy} onChange={event => setVersion(event.target.value)}>
          {versions.map(item => <option key={item} value={item}>{item}</option>)}</select></Field>
        <Field label="金标跑几遍"><input type="number" min={1} max={5} value={runs} disabled={job.busy} style={{ width: "4.5rem" }}
          onChange={event => setRuns(Number(event.target.value) || 3)} /></Field>
        <Field label="银标跑前多少份" hint="0 表示不跑银标"><input type="number" min={0} max={500} value={silverLimit} disabled={job.busy} style={{ width: "5.5rem" }}
          onChange={event => setSilverLimit(Math.max(0, Number(event.target.value) || 0))} /></Field>
        <label className="row-gap"><input type="checkbox" checked={fresh} disabled={job.busy} onChange={event => setFresh(event.target.checked)} />重新真跑一遍</label>
        <div className="filter-actions"><Button variant="primary" disabled={job.busy || picked.size === 0}
          onClick={() => job.start("/evals/selection", { prompt_version: version, candidates: initial.candidates.map(item => item.key).filter(key => picked.has(key)), runs, silver_limit: silverLimit, fresh })}>
          {job.busy ? "正在跑…" : `一键各跑 ${runs} 遍`}</Button></div>
      </div>
      <div className="checks" role="group" aria-label="候选模型">
        {initial.candidates.map(item => <label key={item.key}><input type="checkbox" checked={picked.has(item.key)} disabled={job.busy}
          onChange={() => toggle(item.key)} />{item.label} <span className="muted">（{item.family}）</span></label>)}
      </div>
      <p className="plain-note">“qwen3.7-plus 开思考”和“关思考”是同一条路由的两个候选：开不开思考是调用时带的参数，模型先在后台想一段再答，想的那段按输出计费，也拖慢首字。</p>
      {(error || job.error) && <ErrorNote>{error || job.error}</ErrorNote>}
      <JobProgress job={job.job} />
      {job.busy && estimates && <p className="plain-note">预计：{estimates.map(item => item.estimate
        ? `${item.label} ${item.calls} 次约 ${item.estimate.cost_usd.toFixed(2)} 美元`
        : `${item.label} ${item.calls} 次（这款还没跑过，估不了）`).join("；")}。</p>}
    </Card>
    {result && <>
      <Card title={`第 ${selection.selection_id} 次选型：提示词 ${result.prompt_version}，金标各 ${result.runs} 遍`}
        note={`${formatTime(selection.created_at)} 开始${selection.status === "finished" ? "，已跑完" : "，还没跑完，表里是已有的部分"}。按下面的权重从好到差排。`}>
        <DataTable rowKey="key" rows={rows} columns={[
          { key: "rank", title: "名次", width: "3.5rem", render: row => order.get(row.key)?.rank ?? "—" },
          { key: "label", title: "模型", render: row => <>{row.label}<small>{row.model || "实际模型未知"}</small></> },
          { key: "gold_f1", title: `金标 F1（${result.runs} 遍均值）`, align: "right", render: row => <><strong>{percent(row.gold_f1)}</strong>
            <small>{row.gold_f1_runs.map(value => percent(value)).join(" / ")}</small></> },
          { key: "spread", title: "几遍最大差", align: "right", render: row => row.spread == null ? "—" : `${(100 * row.spread).toFixed(1)} 个百分点` },
          { key: "silver_f1", title: "银标 F1", align: "right", render: row => <>{percent(row.silver_f1)}{row.silver_author && row.silver_f1 != null ? " ※" : ""}<small>{row.silver_docs} 份</small></> },
          { key: "fatal", title: "致命错误", align: "right", render: row => row.fatal == null ? "—" : row.fatal ? <Tag tone="bad">{row.fatal} 条</Tag> : <Tag tone="good">0</Tag> },
          { key: "cost", title: "单份费用", align: "right", render: row => <>{formatUsd(row.cost_per_doc_usd)}<small>一年约 {formatUsd(row.yearly_cost_usd)}</small></> },
          { key: "ttft", title: "首字延迟 中位 / 95 分位", align: "right", render: row => `${formatMs(row.ttft_ms_p50)} / ${formatMs(row.ttft_ms_p95)}` },
          { key: "total", title: "单份总耗时", align: "right", render: row => formatMs(row.total_ms_p50) },
          { key: "fail", title: "失败率", align: "right", render: row => percent(row.fail_rate) },
          { key: "score", title: "综合分", align: "right", render: row => order.get(row.key) ? <strong>{order.get(row.key).score}</strong> : "没跑完" },
        ]} />
        <p className="plain-note">{initial.silver_note} 判断两款谁更好：先看致命错误是不是 0；再看金标 F1 的差有没有超过两款里较大的那个“几遍最大差”，没超过就算打平；打平比单份费用，再打平比耗时。
          一年的账按最近一年 {result.yearly_docs} 份回购公告算。</p>
      </Card>
      <Card title="按什么排：调权重" note="每一项先在候选之间拉成 0 到 1（最好的 1 分，最差的 0 分），再按权重加起来。金标上有致命错误的不过门槛，排在最后。调权重只重新排序，不重跑。">
        {DIMS.map(key => <label className="weight-row" key={key}>
          <span>{initial.weight_labels[key].split("（")[0]}</span>
          <input type="range" min={0} max={100} step={5} value={weights[key]} aria-label={initial.weight_labels[key]}
            onChange={event => setWeights({ ...weights, [key]: Number(event.target.value) })} />
          <strong>{weights[key]}</strong>
        </label>)}
        <p className="plain-note">{DIMS.map(key => initial.weight_labels[key]).join("；")}。</p>
      </Card>
      <Card title="导出：模型选型评估表" note="课表“交出什么”那张表的数字部分。复制后贴进选型评估表，再写上你的结论和理由。"
        actions={<Button small onClick={async () => { await navigator.clipboard.writeText(selection.markdown); setCopied(true); }}>{copied ? "已复制" : "复制"}</Button>}>
        <div className="md-box">{selection.markdown}</div>
      </Card>
    </>}
    <Card title="换主力模型只改配置" note="程序里调模型写的是路由名 buyback；它背后接哪一款，只在网关配置里写一处。">
      <p>定了主力之后，由主控敲一条命令：<code>make switch-main-model ROUTE=候选路由名</code>。它只改网关配置里 buyback 下面 model 那一行，然后让网关重新读配置。
        程序、测试、页面一行不动。换完回“成绩单”页对 buyback 再测一次基线，核验页抽一份公告，结果上记的模型名就是新的。</p>
      <p className="plain-note">退回去也是同一条命令：<code>make switch-main-model ROUTE=qwen-plus</code>（qwen-plus 这条候选路由一直指着原来的 qwen3.7-plus）。</p>
    </Card>
  </>;
}
