"use client";

import Link from "next/link";
import { useState } from "react";
import { Button, Card, DataTable, ErrorNote, Stat, StatGrid, Tag } from "../../../components/ui";
import { api } from "../../../lib/client";
import { formatTime } from "../../../lib/format";
import { percent } from "../_components/format";

// 银标抽检：随机抽 10 份逐格看，记下有错的份数，算银标错误率。
export default function Spot({ initial, hasSilver }) {
  const [batch, setBatch] = useState(initial);
  const [state, setState] = useState({ busy: false, error: "", recorded: false });

  async function call(path, done) {
    setState({ busy: true, error: "", recorded: false });
    try {
      const result = await api(path, { method: "POST", body: {} });
      setBatch(result);
      setState({ busy: false, error: "", recorded: done });
    } catch (failure) {
      setState({ busy: false, error: failure.message, recorded: false });
    }
  }

  const first = batch?.docs.find(doc => !doc.done);
  const verdict = !batch?.complete ? null : batch.wrong_docs === 0 ? ["good", "0 份有错：照常用。"]
    : batch.wrong_docs === 1 ? ["warn", "1 份有错：看错在哪一类，能用程序规则拦的补规则后重新生成再抽；拦不住的，看银标分时把这类格单独扣出来。"]
    : ["bad", "2 份及以上有错：这批银标先不用，只用金标打分，改了生成办法再说。"];
  return <Card title="抽检" note="随机抽 10 份银标，像核金标一样逐格对原件。10 份全对，也只能说明错误率在 26% 以下的把握有 95%：抽检是拦大面积出错的，不是证明它没错。"
    actions={<Button disabled={state.busy || !hasSilver} onClick={() => call("/evals/silver/spot", false)}>{batch ? "重新随机抽 10 份" : "随机抽 10 份"}</Button>}>
    {state.error && <ErrorNote>{state.error}</ErrorNote>}
    {!hasSilver && <div className="plain-note">还没有银标，抽不了。</div>}
    {batch && <>
      <StatGrid>
        <Stat label="看完的份数" value={`${batch.done} / ${batch.total}`} tone={batch.complete ? "good" : undefined} hint={`这一批抽于 ${formatTime(batch.created_at)}，随机种子 ${batch.seed}`} />
        <Stat label="有错的份数" value={batch.wrong_docs} tone={batch.wrong_docs ? "bad" : undefined} />
        <Stat label="银标错误率" value={percent(batch.error_rate, 0)} hint="有错的份数 ÷ 看完的份数" />
        <Stat label="错格" value={`${batch.wrong_cells} / ${batch.cells}`} hint="看过的格里判错的" />
      </StatGrid>
      {verdict && <div className={verdict[0] === "good" ? "ok-note" : verdict[0] === "warn" ? "warn-note" : "error-note"}>按第 3 课拍的板：{verdict[1]}</div>}
      <div className="row-gap" style={{ marginBottom: ".75rem" }}>
        {first && <Link className="button primary" href={`/evals/silver/${batch.batch_id}/${first.announcement_id}`}>{batch.done ? "接着抽检" : "开始抽检"}</Link>}
        {batch.complete && <Button variant="primary" disabled={state.busy} onClick={() => call(`/evals/silver/spot/${batch.batch_id}/finish`, true)}>
          {state.recorded ? "已登记" : "登记银标错误率"}</Button>}
      </div>
      {state.recorded && <div className="ok-note">已登记：银标错误率、银标错格率。</div>}
      <DataTable rowKey="announcement_id" rows={batch.docs} columns={[
        { key: "name", title: "公司", render: row => <>{row.security_name}<small>{row.security_code}</small></> },
        { key: "title", title: "公告", render: row => <Link href={`/evals/silver/${batch.batch_id}/${row.announcement_id}`}>{row.title}</Link> },
        { key: "judged", title: "看过的格", align: "right", render: row => row.done ? <Tag tone="good">8 / 8</Tag> : `${row.judged} / 8` },
        { key: "wrong", title: "错格", align: "right", render: row => row.wrong ? <Tag tone="bad">{row.wrong}</Tag> : 0 },
        { key: "wrong_fields", title: "错在哪一格", render: row => row.wrong_fields.join("、") || "—" },
      ]} />
    </>}
  </Card>;
}
