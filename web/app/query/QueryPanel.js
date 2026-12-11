"use client";

import { useEffect, useState } from "react";
import { Button, Card, DataTable, ErrorNote, Field, Loading, Stat, StatGrid } from "../../components/ui";
import { api } from "../../lib/client";
import { formatMs, formatNumber, formatUsd } from "../../lib/format";
import { cardLabels, quizProgress, runKey, saveText } from "../../lib/query-pit";
import Result from "./Result";

const post = (path, body) => api(path, { method: "POST", body });

export default function QueryPanel({ role, asOf }) {
  const [question, setQuestion] = useState("");
  const [run, setRun] = useState("");
  const [report, setReport] = useState(null);
  const [turn, setTurn] = useState(null);
  const [result, setResult] = useState(null);
  const [field, setField] = useState("sample");
  const [comment, setComment] = useState("");
  const [denial, setDenial] = useState(null);
  const [immutable, setImmutable] = useState(null);
  const [busy, setBusy] = useState("正在读取上次进度…");
  const [error, setError] = useState("");
  const storageKey = runKey(role, asOf);

  useEffect(() => {
    const ctl = new AbortController();
    async function resume() {
      const saved = localStorage.getItem(storageKey);
      if (!saved) return;
      setRun(saved);
      const data = await api(`/query/runs/${saved}`, { signal: ctl.signal });
      if (ctl.signal.aborted) return;
      setReport(data);
      const progress = quizProgress(data.items, data.turns);
      setTurn(progress.turn || null);
      setResult(data.turns.filter(t => t.decision?.decision === "confirm").at(-1) || null);
    }
    resume().catch(e => { if (!ctl.signal.aborted) setError(e.message); })
      .finally(() => { if (!ctl.signal.aborted) setBusy(""); });
    return () => ctl.abort();
  }, [storageKey]);

  async function act(label, fn) {
    if (busy) return;
    setError(""); setBusy(label);
    try { await fn(); } catch (e) { setError(e.message); } finally { setBusy(""); }
  }

  async function next(id, data) {
    const { next: todo, turn: existing } = quizProgress(data.items, data.turns);
    if (!todo) { setTurn(null); return; }
    setTurn(existing || await post("/query/draft", { quiz_run: id, quiz_no: todo.no }));
    setComment(""); setField("sample");
  }

  async function tenQuestions(fresh) {
    const id = fresh || !run ? crypto.randomUUID().replaceAll("-", "") : run;
    let data;
    if (id !== run) {
      const { items } = await api("/query/questions");
      data = { items, turns: [] };
      localStorage.setItem(storageKey, id);
      setRun(id); setResult(null);
    } else {
      data = await api(`/query/runs/${id}`);
    }
    setReport(data);
    await next(id, data);
  }

  async function confirm() {
    const completed = await post(`/query/${turn.id}/confirm`);
    setResult(completed); setTurn(null); setComment("");
    if (turn.quiz_no) {
      const data = await api(`/query/runs/${run}`);
      setReport(data);
      await next(run, data);
    }
  }

  const summary = report?.summary;
  return <>
    <Card title="提问">
      <form onSubmit={event => {
        event.preventDefault();
        act("正在生成口径卡…", async () => {
          const draft = await post("/query/draft", { question: question.trim() });
          setTurn(draft); setComment(""); setResult(null); setField("sample");
        });
      }}>
        <Field label="统计问题" wide><textarea rows={2} maxLength={1200} value={question}
          placeholder="例如，2025 年新推出回购的公司有多少家？" onChange={e => setQuestion(e.target.value)} /></Field>
        <div className="lesson-actions"><Button type="submit" variant="primary" disabled={!!busy || !question.trim()}>生成口径卡</Button>
          <Button disabled={!!busy} onClick={() => act("正在读取下一题…", () => tenQuestions(false))}>
            {run ? "继续十问" : "依次开始十问"}</Button>
          {summary?.completed === 10 && <Button disabled={!!busy} onClick={() => act("正在开始新一轮…", () => tenQuestions(true))}>另起一轮十问</Button>}
        </div>
      </form>
    </Card>
    {busy && <Loading>{busy}</Loading>}
    {error && <ErrorNote>{error}</ErrorNote>}
    {turn && <Card title={turn.quiz_no ? `第 ${turn.quiz_no} 题 · 第 ${turn.attempt} 版口径卡` : "待审口径卡"} note={turn.question}>
      <dl className="lesson-facts">{Object.entries(cardLabels).map(([key, label]) =>
        <div key={key}><dt>{label}</dt><dd>{turn.card?.[key] || "未说明"}</dd></div>)}</dl>
      {turn.feedback && <p>上次打回意见　{turn.feedback}</p>}
      <details><summary>查看查询语句和逐句说明</summary><pre className="lesson-sql">{turn.sql}</pre>
        <ol>{turn.explanation?.map((line, i) => <li key={i}>{line}</li>)}</ol></details>
      <div className="lesson-actions"><Button variant="primary" disabled={!!busy} onClick={() => act("正在执行已确认的查询…", confirm)}>确认口径，执行查询</Button></div>
      <div className="filters"><Field label="要改哪一项"><select value={field} onChange={e => setField(e.target.value)}>
        {Object.entries(cardLabels).map(([key, v]) => <option key={key} value={key}>{v}</option>)}</select></Field>
        <Field wide label="打回意见"><input maxLength={1000} value={comment} onChange={e => setComment(e.target.value)} placeholder="写出哪一项错、应该怎么数" /></Field>
        <Button disabled={!!busy || !comment.trim()} onClick={() => act("正在按意见重写…", async () => {
          const revised = await post(`/query/${turn.id}/reject`, { field, comment: comment.trim() });
          setTurn(revised); setComment("");
        })}>打回并重写</Button></div>
    </Card>}
    <Result turn={result} />
    {run && <Card title="十问记录" note="按当前岗位和回放日期保存进度。确认本题后，页面自动打开下一题。">
      {summary && <StatGrid>
        <Stat label="已答问题" value={summary.completed} unit="/ 10" />
        <Stat label="答案和口径都对" value={summary.rate == null ? "—" : formatNumber(summary.rate)} unit="%" hint={`共 ${summary.correct} 题答对`} />
        <Stat label="找出口径陷阱" value={summary.found} unit={`/ ${summary.planted}`} />
        <Stat label="平均响应时间" value={formatMs(summary.avg_ms)} hint={`最慢 ${formatMs(summary.max_ms)}`} />
        <Stat label="平均每问费用" value={formatUsd(summary.avg_cost_usd)} hint={`有费用记录 ${summary.cost_known} / ${summary.completed} 题`} />
      </StatGrid>}
      {report?.turns?.length > 0 && <details><summary>逐题查看各版口径和意见</summary><DataTable rows={report.turns} columns={[
        { key: "quiz_no", title: "题号" }, { key: "attempt", title: "版次" }, { key: "question", title: "问题" },
        { key: "decision", title: "决定", render: t => ({ confirm: "确认", reject: "打回" }[t.decision?.decision] || "待审") },
        { key: "comment", title: "意见", render: t => t.decision?.comment || "—" },
        { key: "card", title: "口径", render: t => Object.values(t.card || {}).join("；") },
      ]} /></details>}
      <div className="lesson-actions"><Button disabled={!!busy || summary?.completed !== 10} onClick={() => act("正在重算并登记指标…", async () => {
        setReport(await post(`/query/runs/${run}/metrics`));
      })}>重算并登记效果</Button>
        <Button disabled={!!busy || !summary?.completed} onClick={() => act("正在导出…", async () => {
          const { filename, markdown } = await api(`/query/runs/${run}/export`);
          saveText(filename, markdown);
        })}>导出问数验收单</Button></div>
    </Card>}
    <Card title="只读账号试改数据" note="向数据库发起一条固定的修改语句，查看它实际返回的结果。">
      <div className="lesson-actions"><Button disabled={!!busy} onClick={() => act("正在验证只读权限…", async () => setDenial(await post("/query/readonly")))}>试着修改公告标题</Button>
        <Button disabled={!!busy} onClick={() => act("正在验证只增权限…", async () => setImmutable(await post("/query/immutable")))}>用应用账号修改回购事件</Button></div>
      {immutable && <p role="status" className={immutable.denied ? "ok-note" : "error-note"}>应用账号{immutable.denied ? "被拒绝" : "获准修改"}<br /><code>{immutable.error}</code></p>}
      {denial && <p role="status" className={denial.denied ? "ok-note" : "error-note"}>{denial.denied ? "数据库已拒绝" : "数据库未拒绝"}<br /><code>{denial.error}</code></p>}
    </Card>
  </>;
}
