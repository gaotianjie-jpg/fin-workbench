"use client";

import Link from "next/link";
import { useState } from "react";
import { Button, Card, DataTable, ErrorNote, Tag } from "../../../components/ui";
import { api } from "../../../lib/client";

// 核完之后：揭晓埋的错例找出几个、漏了哪几个，并把数字登记成这一课的效果。
export default function Finish({ complete, traps }) {
  const [state, setState] = useState({ busy: false, error: "", recorded: false });
  if (!complete || !traps) return null;

  async function record() {
    setState({ busy: true, error: "", recorded: false });
    try {
      await api("/evals/gold/finish", { method: "POST" });
      setState({ busy: false, error: "", recorded: true });
    } catch (failure) {
      setState({ busy: false, error: failure.message, recorded: false });
    }
  }

  const missed = traps.items.filter(item => !item.found);
  return <Card title={`埋的错例：找出 ${traps.found} 个，漏了 ${missed.length} 个`}
    note="20 份全部核完才显示。漏掉的那几格现在还是错的答案，点进去改正，金标才算干净。"
    actions={<Button variant="primary" disabled={state.busy} onClick={record}>{state.recorded ? "已登记" : "登记这一课的效果数字"}</Button>}>
    {state.error && <ErrorNote>{state.error}</ErrorNote>}
    {state.recorded && <div className="ok-note">已登记：埋的错例找出个数、找出比例、金标改动格数、核定用时。</div>}
    <DataTable rowKey={row => `${row.announcement_id}/${row.field}`} rows={traps.items} columns={[
      { key: "found", title: "结果", width: "5rem", render: row => row.found ? <Tag tone="good">找出</Tag> : <Tag tone="bad">漏了</Tag> },
      { key: "trap_label", title: "埋的是哪种错" },
      { key: "field_label", title: "字段" },
      { key: "planted", title: "埋进去的值", render: row => row.planted?.value ?? "（空）" },
      { key: "truth", title: "原来预填的值", render: row => row.truth?.value ?? "（空）" },
      { key: "answer", title: "你定的答案", render: row => row.action === "correct" ? (row.cell?.value ?? "（空）") : "照埋进去的值确认了" },
      { key: "open", title: "", render: row => <Link href={`/evals/gold/${row.announcement_id}`}>打开这一份</Link> },
    ]} />
  </Card>;
}
