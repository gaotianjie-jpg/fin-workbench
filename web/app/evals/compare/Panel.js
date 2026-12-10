"use client";

import { useEffect, useState } from "react";
import { Button, Card, DataTable, ErrorNote, Field, Tag } from "../../../components/ui";
import { api } from "../../../lib/client";
import { formatTime } from "../../../lib/format";
import { percent } from "../_components/format";
import { JobProgress, useJob } from "../_components/useJob";

const TONE = { 变好: "better", 变坏: "worse" };

// 前后对比：选改之前和改之后两版，各测一遍（测过的不重跑），出一张对照表。和 make eval-compare 出的是同一张。
export default function Panel({ options }) {
  const versions = options.prompt_versions.map(item => item.version);
  const numbered = versions.filter(version => /^v\d+$/.test(version)).sort((a, b) => Number(a.slice(1)) - Number(b.slice(1)));
  const [base, setBase] = useState(numbered.at(-2) || numbered[0] || versions[0]);
  const [next, setNext] = useState(numbered.at(-1) || versions[0]);
  const [route, setRoute] = useState("buyback");
  const [rerun, setRerun] = useState(true);
  const [result, setResult] = useState(null);
  const [error, setError] = useState("");
  const [copied, setCopied] = useState(false);
  const job = useJob({ kind: "compare", onDone: found => setResult(found) });

  useEffect(() => {
    let cancelled = false;
    setError("");
    api(`/evals/compare?base=${encodeURIComponent(base)}&new=${encodeURIComponent(next)}&route=${encodeURIComponent(route)}`)
      .then(found => { if (!cancelled) setResult(found); })
      .catch(failure => { if (!cancelled) { setResult(null); setError(failure.message); } });
    return () => { cancelled = true; };
  }, [base, next, route]);

  async function copy() {
    await navigator.clipboard.writeText(result.markdown);
    setCopied(true);
  }

  const columns = result?.rows.length ? [
    { key: "name", title: "指标" },
    { key: "base", title: `改之前（${result.base.prompt_version}）`, align: "right", render: row => row.base_text },
    ...(result.rerun ? [{ key: "rerun", title: `${result.base.prompt_version} 另一遍`, align: "right", render: row => row.rerun_text }] : []),
    { key: "new", title: `改之后（${result.new.prompt_version}）`, align: "right", render: row => <strong>{row.new_text}</strong> },
    { key: "delta", title: "变化", align: "right", render: row => <span className={TONE[row.verdict] || ""}>{row.delta_text}</span> },
    { key: "verdict", title: "", render: row => row.verdict === "变好" ? <Tag tone="good">变好</Tag> : row.verdict === "变坏" ? <Tag tone="bad">变坏</Tag> : row.verdict },
  ] : [];

  return <>
    <Card title="比哪两版" note="两版都按现在的金标、银标答案和同一版错误分级清单打分。测过的不会重跑；勾上“改之前那版再跑一遍”，能看出同一版跑两遍差多少，分差比它小的不算数。">
      <div className="filters">
        <Field label="改之前"><select value={base} disabled={job.busy} onChange={event => setBase(event.target.value)}>
          {versions.map(version => <option key={version} value={version}>{version}</option>)}</select></Field>
        <Field label="改之后"><select value={next} disabled={job.busy} onChange={event => setNext(event.target.value)}>
          {versions.map(version => <option key={version} value={version}>{version}</option>)}</select></Field>
        <Field label="模型路由"><select value={route} disabled={job.busy} onChange={event => setRoute(event.target.value)}>
          {options.routes.map(item => <option key={item.route} value={item.route}>{item.label}</option>)}</select></Field>
        <label className="row-gap"><input type="checkbox" checked={rerun} onChange={event => setRerun(event.target.checked)} />改之前那版再跑一遍</label>
        <div className="filter-actions"><Button variant="primary" disabled={job.busy}
          onClick={() => job.start("/evals/compare", { base, new: next, route, rerun_base: rerun })}>{job.busy ? "正在跑…" : "跑回归，出对比"}</Button></div>
      </div>
      {(error || job.error) && <ErrorNote>{error || job.error}</ErrorNote>}
      <JobProgress job={job.job} />
      {result?.stopped && <ErrorNote>有没跑完的：{result.stopped}。再点一次接着跑。</ErrorNote>}
      {result?.missing?.length > 0 && <div className="warn-note">还没测过：{result.missing.join("、")}。点“跑回归，出对比”。</div>}
    </Card>
    {result?.rows.length > 0 && <>
      <Card title="前后对照表" note={`改之前：成绩单 #${result.base.id}（${formatTime(result.base.created_at)}）；改之后：成绩单 #${result.new.id}（${formatTime(result.new.created_at)}）。金标 ${result.new.gold_docs ?? 0} 份，日常银标 ${result.new.silver_docs ?? 0} 份。`}>
        {result.flags.map(flag => <div key={flag.text} className={flag.tone === "bad" ? "error-note" : flag.tone === "good" ? "ok-note" : "warn-note"}>{flag.text}</div>)}
        <DataTable rowKey="name" rows={result.rows} columns={columns} />
        <p className="plain-note">
          {result.noise != null && <>同一版跑两遍，金标 F1 相差 {(100 * result.noise).toFixed(1)} 个百分点。</>}
          {result.base.gold_cells ? <>金标一共 {result.base.gold_cells} 个有值的格，一格约合 {(100 / result.base.gold_cells).toFixed(1)} 个百分点。</> : null}
          合不合由你看数决定，规矩要在看数之前定好。</p>
        {result.holdout.some(item => item.view) && <p className="plain-note">留出那份银标（每版只看一次）：
          {result.holdout.filter(item => item.view).map(item => `${item.label} F1 ${percent(item.view.scores.overall.f1)}`).join("；")}。</p>}
      </Card>
      <Card title="各种错的条数变化" note="选定修的那一类应该明显变少；同时看别的类有没有变多（修一类错引出另一类是常事）。">
        <DataTable rowKey="kind" rows={result.kinds} empty="两版都没有错格。" columns={[
          { key: "label", title: "哪种错", render: row => <>{row.label}<small>{row.type}</small></> },
          { key: "base", title: "改之前", align: "right" }, { key: "new", title: "改之后", align: "right" },
          { key: "delta", title: "变化", align: "right", render: row => <span className={row.delta < 0 ? "better" : row.delta > 0 ? "worse" : ""}>{row.delta > 0 ? "+" : ""}{row.delta}</span> },
        ]} />
      </Card>
      <Card title="贴进合并请求的那一段" note="和 make eval-compare 出的是同一张表，只有数字，没有公告原文。"
        actions={<Button small onClick={copy}>{copied ? "已复制" : "复制"}</Button>}>
        <div className="md-box">{result.markdown}</div>
      </Card>
    </>}
  </>;
}
