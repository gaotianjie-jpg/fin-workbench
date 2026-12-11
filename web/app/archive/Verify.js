"use client";
import Link from "next/link";
import { useState } from "react";
import { Button, Card, DataTable, ErrorNote, Field } from "../../components/ui";
import { api } from "../../lib/client";
import { formatNumber } from "../../lib/format";

export default function Verify({ replay }) {
  const [count, setCount] = useState("5");
  const [result, setResult] = useState(null);
  const [error, setError] = useState("");
  const [busy,setBusy] = useState(false);
  async function check(e) {
    e.preventDefault(); setBusy(true); setError(""); setResult(null);
    try { setResult(await api(`/archive/verify?count=${encodeURIComponent(count)}`, {method:"POST"})); }
    catch (e) { setError(e.message); }
    finally { setBusy(false); }
  }
  return <Card title="随机抽查校验码" note="从目录随机抽已归档公告，重读文件全部字节，和登记的 SHA-256 对比。">
    <form onSubmit={check}><Field label="抽查份数"><input type="number" required min="1" max="100" value={count}
      onChange={e=>setCount(e.target.value)}/></Field><Button type="submit" disabled={busy || replay}>
      {busy ? "正在核对" : "抽查校验码"}</Button></form>
    {error && <ErrorNote>{error}</ErrorNote>}
    {result && <><p role="status">一致 {result.matches} / {result.total} 份，一致率 {result.percent == null ? "—" : formatNumber(result.percent)+"%"}</p>
      <DataTable rows={result.items} columns={[{key:"id",title:"公告编号",render:r=><Link href={`/events/${r.id}`}>{r.id}</Link>},{key:"detail",title:"核对结果"}]}/></>}
  </Card>;
}
