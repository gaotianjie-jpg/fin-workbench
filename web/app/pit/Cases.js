"use client";

import { useEffect, useState } from "react";
import { Button, Card, DataTable, EmptyState, ErrorNote, Field, Loading, Stat, StatGrid } from "../../components/ui";
import { api, setCookie } from "../../lib/client";
import { formatNumber, formatTime } from "../../lib/format";
import { AS_OF_COOKIE } from "../../lib/roles";

const fields = { amount_lower: "金额下限（元）", amount_upper: "金额上限（元）", price_cap: "价格上限（元/股）", repurchased_amount: "已回购金额（元）" };

function replay(date) {
  setCookie(AS_OF_COOKIE, date);
  window.location.reload();
}

function proof(row, field) {
  const evidence = row.evidence?.[field];
  const link = "/events/" + encodeURIComponent(row.announcement_id);
  if (!evidence?.page || !evidence.quote) return <a href={link}>核验原件</a>;
  return <a href={link + "?" + new URLSearchParams({ event: row.id, field })}>第 {evidence.page} 页原句</a>;
}

export default function Cases({ items, selectedId, asOf }) {
  const first = items.find(c => c.case_id === selectedId) || items[0];
  const [id, setId] = useState(first?.case_id || "");
  const choice = items.find(c => c.case_id === id);
  const [rows, setRows] = useState(null);
  const [chainError, setChainError] = useState("");
  const [score, setScore] = useState(null);
  const [scoreError, setScoreError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!choice) return;
    const ctl = new AbortController();
    setRows(null); setChainError("");
    api("/pit/chain?" + new URLSearchParams({ security_code: choice.security_code, first_plan_date: choice.first_plan_date }), { signal: ctl.signal })
      .then(data => { if (!ctl.signal.aborted) setRows(data.items); })
      .catch(e => { if (!ctl.signal.aborted) setChainError(e.message); });
    return () => ctl.abort();
  }, [choice]);

  function remember(caseId) {
    const url = new URL(window.location.href);
    url.searchParams.set("case", caseId);
    window.history.replaceState(null, "", url);
  }

  const current = rows?.at(-1);
  return <Card title="更正公告前后" note="每行代表一个当时能读到的版本。切换日期后，留意最后一行的公告编号和金额。">
    {items.length === 0 ? <EmptyState>当前时点没有可演示的案例。回到现在查看已准备的轮次。</EmptyState> : <>
      <Field label="选择一轮回购" wide><select disabled={!rows && !chainError} value={id} onChange={e => {
        if (e.target.value === id) return;
        remember(e.target.value); setRows(null); setId(e.target.value);
      }}>{items.map(c => <option key={c.case_id} value={c.case_id}>{c.security_name}（{c.security_code}） · 首次预案 {c.first_plan_date}</option>)}</select></Field>
      {choice?.after_date && <div className="lesson-actions">
        <Button onClick={() => { remember(id); replay(choice.before_date); }}>拨到更正前一天 · {choice.before_date}</Button>
        <Button onClick={() => { remember(id); replay(choice.after_date); }}>拨到更正后一天 · {choice.after_date}</Button>
      </div>}
      <p>读取时点　{asOf ? asOf + " 15:00（上海）" : "现在"}</p>
      {chainError ? <ErrorNote>{chainError}</ErrorNote> : !rows ? <Loading>正在读取版本…</Loading> : <>
        {current && <p>此时读到第 <b>{current.revision}</b> 版，来源公告 <b>{current.announcement_id}</b>。</p>}
        <DataTable rows={rows} rowKey="announcement_id" empty="这个时点还没有这轮回购的可用记录" columns={[
          { key: "revision", title: "版本" }, { key: "title", title: "来源公告", render: r => <><a href={`/events/${encodeURIComponent(r.announcement_id)}`}>{r.title}</a><small>{r.announcement_id}</small></> },
          { key: "available_at", title: "可用时刻", render: r => formatTime(r.available_at) },
          { key: "stage", title: "阶段" },
          ...Object.entries(fields).map(([k, title]) => ({ key: k, title, align: "right", render: r => formatNumber(r[k], 4) })),
          { key: "proof", title: "出处", render: r => proof(r, choice?.field || Object.keys(fields).find(k => r.evidence?.[k]?.quote)) },
        ]} /></>}
    </>}
    <div className="lesson-actions"><Button disabled={busy} onClick={async () => {
      setBusy(true); setScoreError("");
      try { setScore(await api("/pit/score", { method: "POST" })); } catch (e) { setScoreError(e.message); } finally { setBusy(false); }
    }}>重算并登记更正前后读对比例</Button></div>
    {scoreError && <ErrorNote>{scoreError}</ErrorNote>}
    {score && <StatGrid>{[["before", "更正前读对"], ["after", "更正后读对"]].map(([key, label]) =>
      <Stat key={key} label={label} value={score[key].percent ?? "未验证"} unit={score[key].total ? "%" : ""}
        hint={`${score[key].right} / ${score[key].total} 轮；只计前后时点都已可见的案例`} />)}</StatGrid>}
  </Card>;
}
