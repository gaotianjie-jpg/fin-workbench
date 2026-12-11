"use client";

import { useState } from "react";
import { Button, Card, DataTable, ErrorNote, Field, Loading, Stat, StatGrid } from "../../components/ui";
import { api, setCookie } from "../../lib/client";
import { formatNumber, formatTime } from "../../lib/format";
import { rulesMarkdown, saveText } from "../../lib/query-pit";
import { AS_OF_COOKIE } from "../../lib/roles";

const DEMO_DATE = "2025-06-03";
const times = { event_at: "事件发生", announced_at: "挂网", ingested_at: "入库", available_at: "可用" };

export default function PitTools({ asOf, rules }) {
  const [id, setId] = useState("");
  const [item, setItem] = useState(null);
  const [probe, setProbe] = useState(null);
  const [stats, setStats] = useState(null);
  const [confirmed, setConfirmed] = useState(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState({});

  async function action(key, doIt) {
    if (busy) return;
    setError({}); setBusy(key);
    try { await doIt(); } catch (e) { setError({ [key]: e.message }); } finally { setBusy(""); }
  }
  function status(key) {
    if (error[key]) return <ErrorNote>{error[key]}</ErrorNote>;
    if (busy === key) return <Loading />;
    return null;
  }

  return <>
    <Card title="试着读未来" note="把回放拨到 2025 年 6 月 3 日收盘。比较四种读法各能看到多少条带标记的未来事件。">
      <div className="lesson-actions">{asOf !== DEMO_DATE && <Button onClick={() => {
        setCookie(AS_OF_COOKIE, DEMO_DATE); window.location.reload();
      }}>拨到埋点日期</Button>}
        <Button variant="primary" disabled={!!busy || asOf !== DEMO_DATE} onClick={() => action("future", async () => {
          setProbe(await api("/pit/future", { method: "POST" }));
        })}>试着读未来</Button></div>{status("future")}
      {probe && <><p>埋入 <b>{probe.total}</b> 条，读取时点 {formatTime(probe.replay_at)}。</p><StatGrid>
        <Stat label="按可用时间读" value={probe.visible} unit="条" tone={probe.visible === 0 ? "good" : "bad"} />
        <Stat label="只看挂网日期" value={probe.by_announcement} unit="条" />
        <Stat label="只看挂网时刻" value={probe.by_announced_time} unit="条" />
        <Stat label="不限时点" value={probe.unfiltered} unit="条" />
      </StatGrid></>}
    </Card>
    <Card title="公告的四个时间">
      <form className="filters" onSubmit={e => {
        e.preventDefault();
        action("item", async () => {
          setItem(null);
          setItem(await api(`/pit/announcement/${encodeURIComponent(id.trim())}`));
        });
      }}>
        <Field label="公告编号"><input value={id} maxLength={100} onChange={e => { setId(e.target.value); setItem(null); }} /></Field>
        <Button type="submit" disabled={!!busy || !id.trim()}>查看时间和原因</Button></form>{status("item")}
      {item && <><h3>{item.title}（{item.announcement_id}）</h3><dl className="lesson-facts">
        {Object.entries(times).map(([key, label]) => <div key={key}><dt>{label}</dt><dd>{item[key] ? formatTime(item[key]) : "来源未提供"}</dd></div>)}</dl>
        <p><b>可用时间怎么算</b>　{item.reason}</p></>}
    </Card>
    <Card title="时点规则卡" note={rules ? `版本 ${rules.version}` : ""}>
      {rules && <ul>{rules.rules.map((t, i) => <li key={i}>{t}</li>)}</ul>}
      <div className="lesson-actions"><Button disabled={!!busy || !rules} onClick={() => action("rules", async () => {
        setConfirmed(await api("/pit/rules/confirm", { method: "POST" }));
      })}>确认现行规则</Button>
        <Button disabled={!confirmed} onClick={() => saveText("第08课-时点规则卡.md", rulesMarkdown(confirmed))}>导出时点规则卡</Button></div>
      {status("rules")}{confirmed && <p className="ok-note">已确认版本 {confirmed.version} · {formatTime(confirmed.confirmed_at)}</p>}
    </Card>
    <Card title="零点公告占比" note="用库里的公告逐条对照两种规则，统计可用时间会改变多少条。">
      <Button disabled={!!busy} onClick={() => action("stats", async () => setStats(await api("/pit/stats")))}>计算零点占比和新旧差异</Button>
      {status("stats")}{stats && <><p>本次覆盖 <b>{formatNumber(stats.total, 0)}</b> 条公告，新旧规则相差 <b>{formatNumber(stats.changed, 0)}</b> 条。</p>
        <DataTable rows={stats.items} rowKey="exchange" columns={[
          { key: "exchange", title: "交易所", render: r => ({ SH: "沪市", SZ: "深市", BJ: "北交所" }[r.exchange] || "待核实") },
          { key: "total", title: "公告数", align: "right" }, { key: "midnight", title: "零点记录", align: "right" },
          { key: "ratio", title: "零点占比", align: "right", render: r => r.total ? formatNumber(100 * r.midnight / r.total) + "%" : "—" },
          { key: "changed", title: "可用时间改变", align: "right" },
        ]} /></>}
    </Card>
  </>;
}
