"use client";

import { useState } from "react";
import RunJson from "../../../components/lab/RunJson";
import { Card, DataTable, ErrorNote, Field, Tag } from "../../../components/ui";
import { api } from "../../../lib/client";
import { formatMs, formatTime, formatUsd } from "../../../lib/format";

const durationLabel = (durations, value) => durations.find(item => item.value === (value ?? null))?.label || value || "不清零";
const limitText = value => value == null ? "不限" : value;

export default function Gateway({ initial, initialChanges, routes }) {
  const [data, setData] = useState(initial);
  const [changes, setChanges] = useState(initialChanges);
  const [editing, setEditing] = useState(null); // { token, max_budget, budget_duration, rpm_limit }
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [burstRoute, setBurstRoute] = useState("qwen-flash");
  const [burst, setBurst] = useState(null);
  const [bursting, setBursting] = useState("");
  const [openRun, setOpenRun] = useState(null);

  async function refresh() {
    const [keys, log] = await Promise.all([api("/gateway/keys"), api("/gateway/changes?limit=10")]);
    setData(keys);
    setChanges(log.items);
  }

  function edit(item) {
    setNotice(""); setError("");
    setEditing({ token: item.token, name: item.alias || item.key_name, max_budget: item.max_budget ?? "", budget_duration: item.budget_duration || "", rpm_limit: item.rpm_limit ?? "" });
  }

  async function save() {
    setBusy(true); setError(""); setNotice("");
    try {
      const saved = await api(`/gateway/keys/${editing.token}/limits`, { method: "POST", body: {
        max_budget: editing.max_budget === "" ? null : Number(editing.max_budget),
        budget_duration: editing.budget_duration || null,
        rpm_limit: editing.rpm_limit === "" ? null : Number(editing.rpm_limit),
      } });
      setNotice(`已生效：花费上限 ${saved.max_budget == null ? "不设" : saved.max_budget + " 美元"}，${durationLabel(data.durations, saved.budget_duration)}，每分钟 ${limitText(saved.rpm_limit)} 次。`);
      setEditing(null);
      await refresh();
    } catch (failure) { setError(failure.message); } finally { setBusy(false); }
  }

  async function fire() {
    setError(""); setOpenRun(null);
    setBursting("准备中…");
    try {
      let current = await api("/lab/batches", { method: "POST", body: { kind: "burst", n: 5, route: burstRoute } });
      setBurst(current);
      for (let seq = 1; seq <= 5; seq += 1) {
        setBursting(`第 ${seq} / 5 次…`);
        await api(`/lab/batches/${current.id}/runs`, { method: "POST", body: { seq } });
        current = await api(`/lab/batches/${current.id}`);
        setBurst(current);
      }
      await refresh();
    } catch (failure) { setError(failure.message); } finally { setBursting(""); }
  }

  const blocked = burst ? burst.runs.filter(run => run.http_status === 429).length : 0;
  return <>
    <Card title="虚拟密钥：预算和限流" note="花费上限到了，网关直接拒绝（状态码 422），不再往百炼发；每分钟次数超了，回 429。带“本系统在用”的是后端调模型用的那一把。">
      {data.notice && <div className="error-note" role="status">{data.notice}</div>}
      <DataTable rowKey="token" rows={data.keys} empty="网关里还没有虚拟密钥。" columns={[
        { key: "name", title: "密钥", render: item => <>{item.alias || "（没起别名）"} {item.is_app && <Tag tone="info">本系统在用</Tag>}{item.blocked && <Tag tone="bad">已停用</Tag>}<small>{item.key_name}</small></> },
        { key: "spend", title: "已花", align: "right", render: item => formatUsd(item.spend) },
        { key: "max_budget", title: "花费上限", align: "right", render: item => item.max_budget == null ? <span className="muted">没设</span> : formatUsd(item.max_budget) },
        { key: "budget_duration", title: "清零周期", render: item => <>{durationLabel(data.durations, item.budget_duration)}{item.budget_reset_at && <small>下次清零 {formatTime(item.budget_reset_at)}</small>}</> },
        { key: "rpm_limit", title: "每分钟最多几次", align: "right", render: item => item.rpm_limit == null ? <span className="muted">不限</span> : item.rpm_limit },
        { key: "actions", title: "", render: item => data.can_manage ? <button type="button" className="button small" onClick={() => edit(item)}>改上限</button> : null },
      ]} />
      {editing && <div className="inline-form">
        <strong>改“{editing.name}”：</strong>
        <Field label="花费上限（美元）" hint="留空 = 不设"><input type="number" min="0" step="0.01" value={editing.max_budget} onChange={event => setEditing({ ...editing, max_budget: event.target.value })} style={{ width: "7rem" }} /></Field>
        <Field label="清零周期"><select value={editing.budget_duration} onChange={event => setEditing({ ...editing, budget_duration: event.target.value })}>
          {data.durations.map(item => <option key={item.value ?? ""} value={item.value ?? ""}>{item.label}</option>)}</select></Field>
        <Field label="每分钟最多几次" hint="留空 = 不限"><input type="number" min="1" step="1" value={editing.rpm_limit} onChange={event => setEditing({ ...editing, rpm_limit: event.target.value })} style={{ width: "7rem" }} /></Field>
        <div className="filter-actions"><button type="button" className="button primary" disabled={busy} onClick={save}>{busy ? "保存中…" : "保存，立即生效"}</button>
          <button type="button" className="button ghost" onClick={() => setEditing(null)}>取消</button></div>
      </div>}
      {notice && <div className="ok-note" role="status">{notice}</div>}
      {error && <ErrorNote>{error}</ErrorNote>}
    </Card>

    <Card title="限流演示：连发 5 次" note="先把上面“本系统在用”那把密钥的每分钟次数改成 3，再点连发。每次只发一句很短的话，几乎不花钱。演示完记得改回去。"
      actions={<><select value={burstRoute} onChange={event => setBurstRoute(event.target.value)} aria-label="路由">
        {routes.map(item => <option key={item.route} value={item.route}>{item.label}</option>)}</select>
        <button type="button" className="button primary" onClick={fire} disabled={!!bursting}>{bursting || "连发 5 次"}</button></>}>
      {burst ? <>
        <DataTable rowKey="id" rows={burst.runs} empty="发送中…" activeKey={openRun} columns={[
          { key: "seq", title: "第几次", width: "4rem" },
          { key: "http_status", title: "状态码", width: "8rem", render: run => run.http_status === 200 ? <Tag tone="good">200 成功</Tag>
            : run.http_status === 429 ? <Tag tone="bad">429 限流</Tag> : run.http_status === 422 ? <Tag tone="bad">422 预算用完</Tag> : <Tag tone="warn">{run.http_status || "没发出去"}</Tag> },
          { key: "error", title: "网关返回的说明", render: run => run.status === "ok" ? <span className="muted">正常回答</span> : run.error },
          { key: "total_ms", title: "耗时", align: "right", render: run => formatMs(run.total_ms) },
          { key: "actions", title: "", render: run => <button type="button" className="button small" onClick={() => setOpenRun(openRun === run.id ? null : run.id)}>{openRun === run.id ? "收起 JSON" : "看 JSON"}</button> },
        ]} />
        {burst.runs.length === 5 && <p className="card-note">{blocked > 0 ? `5 次里有 ${blocked} 次被限流（429）。说明里写的是“这把密钥”超了限，是网关拦的，改网关的设置就行；如果是百炼拦的，说明里会是百炼的错误码。限流窗口一分钟后清零。`
          : "5 次都成功了：这把密钥现在的每分钟次数够用。把它改成 3 再试。"}</p>}
        {openRun && <RunJson runId={openRun} onClose={() => setOpenRun(null)} />}
      </> : <div className="empty">还没发。</div>}
    </Card>

    <Card title="上限改动记录" note="每改一次记一行：谁、什么时候、从多少改到多少。">
      <DataTable rows={changes} empty="还没有改过。" columns={[
        { key: "created_at", title: "时间", render: item => formatTime(item.created_at) },
        { key: "key_alias", title: "密钥", render: item => item.key_alias || item.key_token.slice(0, 8) },
        { key: "before", title: "改之前", render: item => `上限 ${limitText(item.before.max_budget)} 美元 · ${durationLabel(data.durations, item.before.budget_duration)} · 每分钟 ${limitText(item.before.rpm_limit)} 次` },
        { key: "after", title: "改之后", render: item => `上限 ${limitText(item.after.max_budget)} 美元 · ${durationLabel(data.durations, item.after.budget_duration)} · 每分钟 ${limitText(item.after.rpm_limit)} 次` },
        { key: "role_code", title: "岗位" },
      ]} />
    </Card>
  </>;
}
