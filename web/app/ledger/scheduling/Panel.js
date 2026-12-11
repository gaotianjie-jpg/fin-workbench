"use client";

import { useEffect, useRef, useState } from "react";
import { Button, Card, DataTable, ErrorNote, Field, Stat, StatGrid, Tag } from "../../../components/ui";
import { api } from "../../../lib/client";
import { formatMs, formatNumber, formatTime } from "../../../lib/format";
import { dailySteps, groupRuns, labels, modes, operationRequest, states } from "../../../lib/scheduling";

function Outcome({ entry }) {
  const r = entry.result;
  if (entry.state !== "success" || !r) return null;
  if (entry.step === "idempotency") return <>
    <p>{r.matched} / {r.compared} 项一致 · {formatNumber(r.ratio)}%</p>
    <DataTable rows={r.tables} rowKey="name" columns={[
      { key: "name", title: "核对项", render: row => row.label || row.name },
      { key: "first", title: "第一遍", render: row => row.first.count },
      { key: "second", title: "第二遍", render: row => row.second.count },
      { key: "matched", title: "内容校验", render: row => !row.included ? "两遍均空，未计入" : <details><summary>{row.matched ? "相同" : "有差异"}</summary><small>第一遍 {row.first.sha256}<br />第二遍 {row.second.sha256}</small></details> },
    ]} /></>;
  if (entry.step === "backup") return <p>备份 {formatNumber(r.bytes, 0)} 字节，耗时 {formatNumber(r.backup_seconds)} 秒。</p>;
  if (entry.step === "backup-clean") return <p>清理时间 {formatTime(r.cleaned_at)}</p>;
  if (entry.step === "restore-drill") return <>
    <p>恢复 {formatNumber(r.restore_seconds)} 秒 · 丢失 {r.lost_rows} 条 · 多出 {r.extra_rows} 条 ·
      核验{r.identical ? "一致" : "有差异"}{r.sequences_checked != null &&
        <> · 已核对 {r.sequences_checked} 个序列，{r.sequence_mismatches?.length ? "有差异：" + r.sequence_mismatches.join("、") : "全部一致"}</>}</p>
    <DataTable rowKey="name" rows={Object.entries(r.tables).map(([name, v]) => ({name, ...v}))} columns={[
      {key:"name", title:"数据表"}, {key:"before", title:"备份时"}, {key:"after", title:"恢复后"},
      {key:"identical", title:"内容校验", render: row => row.identical ? "一致" : "有差异"},
    ]} /></>;
  return null;
}

function RunLog({ run, open }) {
  const daily = run.title === "每日任务链";
  return <details open={open || undefined} className="schedule-log">
    <summary>{run.day} · {run.title} · {modes[run.mode] || "定时"} · {states[run.state] || "待执行"} · {formatTime(run.stamp)}</summary>
    <small>运行编号 {run.run_id}　班次 {run.slot || "—"}
      {run.start_date && run.end_date && <>　整条运行耗时 {formatMs(Date.parse(run.end_date) - Date.parse(run.start_date))}</>}
    </small>
    {daily && <div className="schedule-chain">{dailySteps.map(step => {
      const event = run.logs.find(log => log.step === step);
      const task = run.tasks?.[step];
      const state = task?.state || event?.state || (run.state === "failed" ? "upstream_failed" : "pending");
      return <Tag key={step} tone={state === "success" ? "good" : ["failed","alert"].includes(state) ? "bad" : "neutral"}>
        {labels[step]} · {states[state] || "待执行"}
        {task && task.retries > 0 ? ` · 重试 ${task.retries} 次` : ""}
        {task?.duration_seconds != null ? ` · ${formatMs(task.duration_seconds * 1000)}` : ""}</Tag>;
    })}</div>}
    <DataTable rows={run.logs} empty="调度器尚未执行第一步。" columns={[
      { key:"recorded_at", title:"记录时刻", render: row => formatTime(row.recorded_at) },
      { key:"step", title:"步骤", render: row => labels[row.step] },
      { key:"attempt", title:"第几次重试", render: row => row.attempt - 1 },
      { key:"state", title:"状态", render: row => states[row.state] },
      { key:"elapsed_ms", title:"耗时", render: row => formatMs(row.elapsed_ms) },
      { key:"message", title:"日志" },
    ]} />
    {run.logs[0] && <Outcome entry={run.logs[0]} />}
  </details>;
}

export default function Panel({ initial }) {
  const [data, setData] = useState(initial);
  const [day, setDay] = useState(initial.archive_days.includes(initial.default_day) ? initial.default_day : initial.archive_days[0] || initial.default_day);
  const [slot, setSlot] = useState("08:00"), [mode, setMode] = useState("archive");
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  const [decision, setDecision] = useState("");
  const [last, setLast] = useState(""), [notice, setNotice] = useState("");
  const alertId = useRef(initial.logs.find(e => e.state === "alert")?.id || 0);
  useEffect(() => {
    const saved = sessionStorage.getItem("lesson10-selection");
    if (saved) {
      try {
        const selection = JSON.parse(saved);
        if (/^\d{4}-\d{2}-\d{2}$/.test(selection.day)) setDay(selection.day);
        if (["08:00","21:00"].includes(selection.slot)) setSlot(selection.slot);
        if (selection.mode === "live" && initial.live) setMode("live");
      } catch { sessionStorage.removeItem("lesson10-selection"); }
    }
    setDecision(sessionStorage.getItem("lesson10-decision") || "");
    let active = true, timer;
    const controller = new AbortController();
    async function poll() {
      try {
        const v = await api("/scheduling/status", {signal:controller.signal});
        if (!active) return;
        const latest = v.logs.find(e => e.state === "alert");
        if (latest && latest.id > alertId.current) {
          // 顶栏由公共层在整页加载时取活动告警。
          window.location.reload();
          return;
        }
        setData(v);
      } catch (failure) { if (active) setError(failure.message); }
      if (active) timer = setTimeout(poll, 4000);
    }
    timer = setTimeout(poll, 1000);
    return () => { active = false; clearTimeout(timer); controller.abort(); };
  }, []);
  async function submit(action, selectedMode = mode, selectedDay = day) {
    sessionStorage.setItem("lesson10-selection", JSON.stringify({day, slot, mode}));
    setBusy(true); setError(""); setNotice("");
    try {
      const {path, options} = operationRequest(action, selectedDay, selectedMode, slot);
      const response = await api(path, options);
      setLast(response.run_id); setNotice("已提交。打开下面的运行记录可查看进度和核对明细。");
    } catch (failure) { setError(failure.message); }
    finally { setBusy(false); }
  }
  async function exportDesign(event) {
    if (!decision.trim()) return;
    event.preventDefault();
    try {
      const response = await fetch("/api/scheduling/design", {cache:"no-store"});
      if (!response.ok) throw new Error("设计导出失败，请检查当前时点和后端连接。");
      const note = (await response.text()) + "\n## 课堂决定\n\n" + decision.trim() + "\n";
      const url = URL.createObjectURL(new Blob([note], {type:"text/markdown;charset=utf-8"}));
      const link = document.createElement("a");
      link.href = url; link.download = "lesson-10-design.md"; link.click();
      setTimeout(() => URL.revokeObjectURL(url), 10000);
    } catch (failure) { setError(failure.message); }
  }
  const groups = groupRuns(data.runs, data.logs);
  return <>
    {data.airflow_error && <ErrorNote>{data.airflow_error}</ErrorNote>}
    {error && <ErrorNote>{error}</ErrorNote>}
    <Card title="每日调度" actions={<a className="button" href={data.airflow_url} target="_blank" rel="noreferrer">打开 Airflow 流程图</a>}
      note="上海时间 08:00、21:00 各跑一次。每次处理前一天、当天、后一天的公告。">
      <div className="filters"><Field label="业务日期"><input type="date" value={day} required onChange={e => setDay(e.target.value)} /></Field>
        <Field label="班次"><select value={slot} onChange={e => setSlot(e.target.value)}><option>08:00</option><option>21:00</option></select></Field>
        <Field label="正常运行的数据来源"><select value={mode} onChange={e => setMode(e.target.value)}><option value="archive">已归档的真实目录和原件</option>
          {data.live && <option value="live">实时来源</option>}</select></Field>
      </div>
      <div className="schedule-actions">
        <Button disabled={busy} onClick={() => submit("run", mode, data.today)}>触发今天的任务</Button>
        <Button disabled={busy || !day} onClick={() => submit("run")}>补跑选定日期</Button>
        <Button variant="primary" disabled={busy || !day} onClick={() => submit("idempotency")}>同日连跑两遍</Button>
      </div>
    </Card>
    <Card title="断网演练" note={data.fast_demo ? "本机快演等待 5、10、20 秒。日常调度等待 5、10、20 分钟。两种运行分别计时。" : "第 1 次失败后等待 5、10、20 分钟重试。第 4 次仍失败，工作台发出告警。"}>
      <div className="schedule-actions"><Button disabled={busy || !day} onClick={() => submit("run","outage")}>仅此一次模拟断网</Button>
        <Button disabled={busy || !day} onClick={() => submit("run")}>恢复并补跑</Button></div>
    </Card>
    <Card title="一次备份与恢复" note="先做快照，再把快照恢复到演练库。系统只删除本次演练库，第二次恢复后逐表核对。">
      <div className="schedule-actions">{["backup","restore-drill","backup-clean"].map(action =>
        <Button key={action} disabled={busy} onClick={() => submit(action,"archive",data.today)}>{labels[action]}</Button>)}</div>
    </Card>
    {notice && <p role="status">{notice}</p>}
    <Card title="本课效果" actions={<a className="button" href="/api/scheduling/design" download onClick={exportDesign}>导出调度、告警和备份设计</a>}>
      <StatGrid>{data.metrics.map(row => <Stat key={row.metric} label={row.metric} value={formatNumber(row.latest.value,3)} unit={row.unit}
        hint={formatTime(row.latest.recorded_at)} />)}</StatGrid>
      <Field label="我的课堂决定（随设计导出）" hint="可填写班次、最长等待时间、何时告警，以及是否保留备份。">
        <textarea value={decision} maxLength={2000} rows={2} onChange={e => {
          setDecision(e.target.value); sessionStorage.setItem("lesson10-decision", e.target.value);
        }} />
      </Field>
      {!data.metrics.length && <p>完成同日核对或恢复演练后，这里会出现实测数。</p>}
    </Card>
    <Card title="最近运行" note="点开一行看各步骤、每次尝试的时间和核对结果。">
      {groups.length ? groups.map(run => <RunLog key={run.run_id} run={run} open={run.run_id === last} />) : <p>还没有运行记录。</p>}
    </Card>
  </>;
}
