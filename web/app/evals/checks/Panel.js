"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { Button, Card, DataTable, ErrorNote, Field, Stat, StatGrid, Tag } from "../../../components/ui";
import { api } from "../../../lib/client";
import { formatMs, formatTime, formatUsd } from "../../../lib/format";
import { percent, routeName } from "../_components/format";
import { defaultTarget, TargetPicker } from "../_components/TargetPicker";
import { JobProgress, useJob } from "../_components/useJob";

const ORDER = ["rules", "twice", "judge", "paraphrase"];
const WHAT = {
  rules: "原句在不在原文、金额写法、上下限、已回购不超过上限、日期不晚于挂网日、阶段和标题对得上",
  twice: "同样的设置再抽一遍，逐格比，不一样的格标可疑",
  judge: "另一家模型看原文和抽取结果，逐字段判对错并引出依据",
  paraphrase: "提示词换一种等价的说法再抽一遍，值变了的格标可疑",
};

// 四种自动核查：跑一批，看每种标了多少格可疑、多花多少钱和时间；再看评委偏不偏。
export default function Panel({ options, initial }) {
  const router = useRouter();
  const [target, setTarget] = useState(() => defaultTarget(options));
  const [size, setSize] = useState(10);
  const [sample, setSample] = useState("new");
  const [batch, setBatch] = useState(initial.batch);
  const [bias, setBias] = useState(initial.bias);
  const [open, setOpen] = useState(null);
  const [variant, setVariant] = useState(null);
  const [error, setError] = useState("");
  const run = useJob({ kind: "checks", onDone: result => { setBatch(result); setOpen(null); router.refresh(); } });
  const biasJob = useJob({ kind: "judge_bias", onDone: result => { setBias(result); router.refresh(); } });
  const summary = batch?.summary;
  const done = summary?.checks;

  async function show(check) {
    setError("");
    try {
      const found = await api(`/evals/checks/${batch.batch_id}/flagged?check=${check}`);
      setOpen({ check, items: found.items });
    } catch (failure) { setError(failure.message); }
  }

  async function showVariant() {
    setError("");
    try { setVariant(await api(`/evals/checks/variant?prompt_version=${encodeURIComponent(batch.prompt_version)}`)); }
    catch (failure) { setError(failure.message); }
  }

  const rows = done ? ORDER.map(key => ({ key, ...done[key] })) : [];
  return <>
    <Card title="跑一批" note="每天进来的新公告没有标准答案，要靠这四种核查看“有没有露出错的迹象”。缺省拿候选池里没有答案的新公告来跑；同样参数上次没跑完的会接着跑。">
      <div className="filters">
        <TargetPicker options={options} value={target} onChange={setTarget} disabled={run.busy} showThinking={false} />
        <Field label="样本"><select value={sample} disabled={run.busy} onChange={event => setSample(event.target.value)}>
          <option value="new">没有答案的新公告</option><option value="gold">金标那 20 份</option></select></Field>
        <Field label="份数"><input type="number" min={1} max={50} value={size} disabled={run.busy} style={{ width: "5rem" }}
          onChange={event => setSize(Number(event.target.value) || 10)} /></Field>
        <div className="filter-actions"><Button variant="primary" disabled={run.busy}
          onClick={() => run.start("/evals/checks", { ...target, sample, size })}>{run.busy ? "正在跑…" : "跑四种核查"}</Button></div>
      </div>
      <p className="plain-note">一份公告要多调 3 次模型：再抽一遍、换说法抽一遍、评委评一遍。评委自动选另一家（抽取是千问就请 DeepSeek）。</p>
      {run.error && <ErrorNote>{run.error}</ErrorNote>}
      <JobProgress job={run.job} estimate={run.started?.estimate} />
      {batch?.stopped && <ErrorNote>没跑完：{batch.stopped}。再点一次接着跑。</ErrorNote>}
    </Card>
    {error && <ErrorNote>{error}</ErrorNote>}
    {batch && summary?.checks && <Card title={`第 ${batch.batch_id} 批的结果`}
      note={`${formatTime(batch.created_at)} · 提示词 ${batch.prompt_version} · ${routeName(batch.route, batch.thinking)}（${summary.base.model || "模型未知"}）· ${summary.docs} 份公告 · 评委 ${batch.judge_route}（${summary.judge_model || "模型未知"}）`}
      actions={<Link className="button small" href="/evals/reconcile">去对表</Link>}>
      <StatGrid>
        <Stat label="换说法后输出不变的比例" value={percent(summary.stable.paraphrase.rate)}
          hint={`${summary.stable.paraphrase.unchanged} / ${summary.stable.paraphrase.cells} 格（两遍里至少一遍有值的格）`} />
        <Stat label="跑两遍输出不变的比例" value={percent(summary.stable.twice.rate)}
          hint={`${summary.stable.twice.unchanged} / ${summary.stable.twice.cells} 格`} />
        <Stat label="单份抽取本身" value={formatUsd(summary.base.cost_per_doc_usd)}
          hint={`${formatMs(summary.base.seconds_per_doc * 1000)}；${summary.base.cost_known}/${summary.docs} 份有费用数据`} />
      </StatGrid>
      <DataTable rowKey="key" rows={rows} activeKey={open?.check} onRowClick={row => show(row.key)} columns={[
        { key: "label", title: "核查", render: row => <><strong>{row.label}</strong><small>{WHAT[row.key]}</small></> },
        { key: "tested", title: "查了几格", align: "right" },
        { key: "flagged", title: "标可疑", align: "right", render: row => row.flagged ? <Tag tone="warn">{row.flagged} 格</Tag> : "0" },
        { key: "rate", title: "可疑比例", align: "right", render: row => percent(row.flag_rate) },
        { key: "cost", title: "每份多花的钱", align: "right", render: row => row.key === "rules" ? "0" : <>{formatUsd(row.extra_cost_per_doc_usd)}<small>{row.cost_known}/{row.docs} 份有数据</small></> },
        { key: "time", title: "每份多花的时间", align: "right", render: row => row.extra_seconds_per_doc == null ? "—" : formatMs(row.extra_seconds_per_doc * 1000) },
      ]} />
      <p className="plain-note">点一行看它标了哪几格、为什么。钱按网关记账的美元数；“再抽一遍”常比第一遍便宜，是因为同一段提示词命中了厂商的输入缓存。</p>
      {open && <><h3>{done[open.check].label}标成可疑的格（{open.items.length}）</h3>
        <DataTable rowKey={row => `${row.announcement_id}/${row.field}`} rows={open.items} empty="这种核查一格都没标。" columns={[
          { key: "title", title: "公告", render: row => <Link href={`/evals/reconcile/${batch.batch_id}/${row.announcement_id}`}>{row.security_name} · {row.title}</Link> },
          { key: "label", title: "字段" },
          { key: "reason", title: "为什么可疑", render: row => <>{row.reason || "—"}{row.detail?.basis && <small>评委的依据：{row.detail.basis}</small>}</> },
        ]} /></>}
      <div className="row-gap" style={{ marginTop: ".75rem" }}>
        <Button small onClick={showVariant}>看“换个说法”用的那一版提示词</Button>
      </div>
      {variant && <div className="split" style={{ marginTop: ".75rem" }}>
        <div><h3>原来的提示词（{variant.prompt_version}）</h3><div className="md-box">{variant.original}</div></div>
        <div><h3>换了说法的（{options.reword_note}，并在末尾要求倒着排字段）</h3>
          <div className="md-box">{variant.reworded ? `${variant.reworded}\n\n${variant.reorder_note}` : "这一版还没生成改写稿，跑一批就有了。"}</div></div>
      </div>}
    </Card>}
    <Card title="评委偏不偏" note="让两家模型各自在金标上抽一遍，再让它们互相当评委：每个评委把自己家的答案和别家的答案都评一遍。评委对自己家的答案更手松，就是偏袒。"
      actions={<Button disabled={biasJob.busy} onClick={() => biasJob.start("/evals/checks/bias", { prompt_version: target.prompt_version })}>
        {biasJob.busy ? "正在跑…" : `用 ${target.prompt_version} 跑一次`}</Button>}>
      {biasJob.error && <ErrorNote>{biasJob.error}</ErrorNote>}
      <JobProgress job={biasJob.job} />
      {bias?.summary?.matrix ? <>
        <p className="plain-note">第 {bias.batch_id} 批 · {formatTime(bias.created_at)} · {bias.summary.docs} 份金标。“实际对的比例”按金标答案算；“漏放”是实际错了、评委却判对的格。</p>
        <DataTable rowKey={row => `${row.judge}/${row.author}`} rows={bias.summary.matrix} columns={[
          { key: "judge", title: "评委", render: row => <>{row.judge}<small>{row.judge_family}</small></> },
          { key: "author", title: "被评的答案是谁抽的", render: row => <>{row.author} {row.same_family ? <Tag tone="warn">自己家</Tag> : <Tag>别家</Tag>}<small>{row.author_model}</small></> },
          { key: "pass_rate", title: "评委判对的比例", align: "right", render: row => <strong>{percent(row.pass_rate)}</strong> },
          { key: "true_rate", title: "实际对的比例", align: "right", render: row => percent(row.true_rate) },
          { key: "missed", title: "漏放", align: "right", render: row => row.with_truth ? `${row.missed} 格` : "—" },
          { key: "false_alarm", title: "误报", align: "right", render: row => row.with_truth ? `${row.false_alarm} 格` : "—" },
          { key: "cost", title: "评一份的钱", align: "right", render: row => formatUsd(row.cost_per_doc_usd) },
        ]} />
      </> : <p className="plain-note">还没跑过。缺省让 buyback（千问）和 buyback-deepseek 互评，20 份金标一共调 80 次评委。</p>}
    </Card>
  </>;
}
