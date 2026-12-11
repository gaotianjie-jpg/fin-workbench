"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { Button, ErrorNote, PdfPanel } from "../../../../../components/ui";
import { api } from "../../../../../lib/client";

// 抽检一份银标：每格点对或错，点完"保存这一份"。
export default function SpotReviewer({ doc }) {
  const router = useRouter();
  const [marks, setMarks] = useState(() => Object.fromEntries(doc.cells.map(cell => [cell.field, { verdict: cell.verdict, note: cell.note || "" }])));
  const [active, setActive] = useState(null);
  const [target, setTarget] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const base = `/evals/silver/${doc.batch_id}`;
  const judged = doc.cells.filter(cell => marks[cell.field].verdict).length;

  function focus(cell) {
    setActive(cell.field);
    // 只给页码和原句，让阅读器按文字去找并画黄框。实测带上确切位置时，有的原件映射不到 PDF 文字层、画不出框。
    setTarget(cell.cell?.page ? { page: cell.cell.page, quote: cell.cell.quote } : null);
  }

  function mark(field, verdict) {
    setMarks(current => ({ ...current, [field]: { ...current[field], verdict } }));
  }

  async function save() {
    setBusy(true);
    setError("");
    try {
      const verdicts = doc.cells.filter(cell => marks[cell.field].verdict)
        .map(cell => ({ field: cell.field, verdict: marks[cell.field].verdict, note: marks[cell.field].note }));
      await api(`/evals/silver/spot/${doc.batch_id}/${encodeURIComponent(doc.announcement_id)}`, { method: "POST", body: { verdicts } });
      router.push(doc.next ? `${base}/${doc.next}` : "/evals/silver");
      router.refresh();
    } catch (failure) {
      setError(failure.message);
      setBusy(false);
    }
  }

  return <div className="split">
    <div className="split-left">
      <div className="doc-nav">
        <div><strong>第 {doc.position} / {doc.total} 份</strong><small>{doc.security_name}（{doc.security_code}）· {doc.title}</small></div>
        <div className="row-gap">
          {doc.previous && <Button small href={`${base}/${doc.previous}`}>上一份</Button>}
          <Button small href="/evals/silver">回抽检清单</Button>
        </div>
      </div>
      <p className="plain-note">已判 {judged} / {doc.cells.length} 格。八格都判过，这一份才算看完。</p>
      <ul className="cell-list">{doc.cells.map(cell => {
        const state = marks[cell.field];
        return <li key={cell.field} onClick={() => focus(cell)}
          className={`cell-item ${state.verdict === "right" ? "done" : state.verdict === "wrong" ? "flagged" : ""} ${active === cell.field ? "active" : ""}`}>
          <div className="cell-head">
            <span className="cell-name">{cell.label}</span>
            <span className={`cell-value ${cell.cell ? "" : "empty-value"}`}>{cell.cell ? cell.cell.value : "（空：原文没写）"}</span>
            <span className="verdict" onClick={event => event.stopPropagation()}>
              <button type="button" className={state.verdict === "right" ? "right on" : "right"} aria-pressed={state.verdict === "right"} onClick={() => mark(cell.field, "right")}>对</button>
              <button type="button" className={state.verdict === "wrong" ? "wrong on" : "wrong"} aria-pressed={state.verdict === "wrong"} onClick={() => mark(cell.field, "wrong")}>错</button>
            </span>
          </div>
          {cell.cell && <div className="cell-quote">第 {cell.cell.page ?? "?"} 页：{cell.cell.quote}</div>}
          {state.verdict === "wrong" && <div className="cell-form" onClick={event => event.stopPropagation()}>
            <input type="text" placeholder="错在哪（例如：原文第 2 页写的是 5,000 万元）" value={state.note}
              onChange={event => setMarks(current => ({ ...current, [cell.field]: { ...current[cell.field], note: event.target.value } }))} />
          </div>}
        </li>;
      })}</ul>
      {error && <ErrorNote>{error}</ErrorNote>}
      <div className="row-gap">
        <Button variant="primary" disabled={busy || judged === 0} onClick={save}>{doc.next ? "保存，看下一份" : "保存，回清单"}</Button>
        <Button variant="ghost" disabled={busy} onClick={() => setMarks(current => Object.fromEntries(Object.entries(current).map(([field, value]) => [field, { ...value, verdict: value.verdict || "right" }])))}>
          没判的格都算对</Button>
      </div>
    </div>
    <div className="split-right">
      <PdfPanel announcementId={doc.announcement_id} target={target} />
    </div>
  </div>;
}
