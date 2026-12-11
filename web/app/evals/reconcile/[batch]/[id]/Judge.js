"use client";

import { useState } from "react";
import { Button, ErrorNote, PdfPanel, Verdict } from "../../../../../components/ui";
import { api } from "../../../../../lib/client";

const REASONS = ["值不对", "单位或数量级错", "原文没写却填了", "原文写了却漏了", "抄错地方", "阶段判错", "原句对不上", "串了别家或别一轮", "其他"];

// 对表时判一份：每格点对或错（记进公共的反馈表，带着这一批的编号、提示词版本和模型）。点错可以再选一个原因。
export default function Judge({ doc }) {
  const [marks, setMarks] = useState(() => Object.fromEntries(doc.cells.map(cell => [cell.field, { verdict: cell.verdict, note: cell.note || "" }])));
  const [active, setActive] = useState(null);
  const [target, setTarget] = useState(null);
  const [error, setError] = useState("");
  const base = `/evals/reconcile/${doc.batch_id}`;
  const judged = doc.cells.filter(cell => marks[cell.field].verdict).length;

  function focus(cell) {
    setActive(cell.field);
    // 只给页码和原句，让阅读器按文字去找并画黄框。实测带上确切位置时，有的原件映射不到 PDF 文字层、画不出框。
    setTarget(cell.cell?.page ? { page: cell.cell.page, quote: cell.cell.quote } : null);
  }

  async function reason(cell, note) {
    setError("");
    setMarks(current => ({ ...current, [cell.field]: { verdict: "wrong", note } }));
    try {
      await api("/feedback", { method: "POST", body: {
        object_type: "buyback_event_field", object_id: doc.announcement_id, field: cell.field, verdict: "wrong",
        note: note || null, context: { ...doc.context, value: cell.cell?.value ?? null },
      } });
    } catch (failure) { setError(failure.message); }
  }

  return <div className="split">
    <div className="split-left">
      <div className="doc-nav">
        <div><strong>第 {doc.position} / {doc.total} 份</strong><small>{doc.security_name}（{doc.security_code}）· {doc.title}</small></div>
        <div className="row-gap">
          {doc.previous && <Button small href={`${base}/${doc.previous}`}>上一份</Button>}
          <Button small href="/evals/reconcile">回对表</Button>
          {doc.next && <Button small variant={judged === doc.cells.length ? "primary" : "default"} href={`${base}/${doc.next}`}>下一份</Button>}
        </div>
      </div>
      <p className="plain-note">这是 {doc.context.prompt_version} / {doc.context.route} 抽的结果。已判 {judged} / {doc.cells.length} 格。
        这里先不给自动核查的结论，免得先入为主；判完回“对表”看它们和你差在哪。</p>
      {error && <ErrorNote>{error}</ErrorNote>}
      <ul className="cell-list">{doc.cells.map(cell => {
        const state = marks[cell.field];
        return <li key={cell.field} onClick={() => focus(cell)}
          className={`cell-item ${state.verdict === "right" ? "done" : state.verdict === "wrong" ? "flagged" : ""} ${active === cell.field ? "active" : ""}`}>
          <div className="cell-head">
            <span className="cell-name">{cell.label}</span>
            <span className={`cell-value ${cell.cell ? "" : "empty-value"}`}>{cell.cell ? cell.cell.value : "（空：模型认为原文没写）"}</span>
            <Verdict objectType="buyback_event_field" objectId={doc.announcement_id} field={cell.field} initial={cell.verdict}
              context={{ ...doc.context, value: cell.cell?.value ?? null }}
              onChange={verdict => setMarks(current => ({ ...current, [cell.field]: { verdict, note: "" } }))} />
          </div>
          {cell.cell && <div className="cell-quote">第 {cell.cell.page ?? "?"} 页：{cell.cell.quote}</div>}
          {state.verdict === "wrong" && <div className="cell-form" onClick={event => event.stopPropagation()}>
            <label className="row-gap"><span className="field-label">错在哪（可不选）</span>
              <select value={state.note} onChange={event => reason(cell, event.target.value)}>
                <option value="">没选</option>{REASONS.map(item => <option key={item} value={item}>{item}</option>)}</select></label>
          </div>}
        </li>;
      })}</ul>
    </div>
    <div className="split-right">
      <PdfPanel announcementId={doc.announcement_id} target={target} />
    </div>
  </div>;
}
