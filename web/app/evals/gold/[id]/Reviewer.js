"use client";

import Link from "next/link";
import { useState } from "react";
import { Button, ErrorNote, PdfPanel, Tag } from "../../../../components/ui";
import { api } from "../../../../lib/client";
import { STRATA } from "../../_components/format";

const BLANK = { value: "", empty: false, page: "", quote: "", note: "", candidates: null, searching: false, error: "", warning: "" };
const HINTS = {
  first_plan_date: "写成 2024年10月8日",
  amount_lower: "带单位，如 6,000万元", amount_upper: "带单位，如 6,000万元",
  price_cap: "如 26.35元/股", repurchased_amount: "带单位，如 25,431,200.00元",
};

// 金标核定：左边是预填的八格，右边是原件。每格要么"确认"，要么"改正"（填对的值并指认原句）。
export default function Reviewer({ doc }) {
  const [cells, setCells] = useState(doc.cells);
  const [active, setActive] = useState(null);
  const [target, setTarget] = useState(null);
  const [editing, setEditing] = useState(null);
  const [form, setForm] = useState(BLANK);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const base = `/evals/gold/${encodeURIComponent(doc.announcement_id)}`;
  const reviewed = cells.filter(cell => cell.review).length;

  function shownCell(cell) {
    return cell.review?.action === "correct" ? cell.review.cell : cell.prefill;
  }

  function focus(cell) {
    setActive(cell.field);
    const shown = shownCell(cell);
    setTarget(shown?.page ? { page: shown.page, quote: shown.quote } : null);
  }

  function advance(next, from) {
    const order = next.map(cell => cell.field);
    const rest = [...next.slice(order.indexOf(from) + 1), ...next].find(cell => !cell.review);
    if (rest) focus(rest);
  }

  async function save(field, body) {
    setBusy(true);
    setError("");
    try {
      const saved = await api(`${base}/review`, { method: "POST", body: { field, ...body } });
      const review = {
        action: saved.action, note: saved.note, reviewed_at: saved.created_at,
        cell: saved.action === "correct" && saved.value != null ? { value: saved.value, page: saved.page, quote: saved.quote } : null,
      };
      const next = cells.map(cell => cell.field === field ? { ...cell, review } : cell);
      setCells(next);
      setEditing(null);
      if (saved.quote_found === false) setError(`已保存。提醒：第 ${saved.page} 页没找到你指认的那句话，建议点开再核一下。`);
      else advance(next, field);
    } catch (failure) {
      if (editing) setForm(current => ({ ...current, error: failure.message }));
      else setError(failure.message);
    } finally {
      setBusy(false);
    }
  }

  function startEdit(cell) {
    const shown = shownCell(cell);
    setEditing(cell.field);
    setForm({ ...BLANK, value: shown?.value || "", page: shown?.page || "", quote: shown?.quote || "", note: cell.review?.note || "" });
    focus(cell);
  }

  async function locate() {
    if (!form.value.trim()) return;
    setForm(current => ({ ...current, searching: true, error: "" }));
    try {
      const found = await api(`${base}/locate?q=${encodeURIComponent(form.value.trim())}`);
      setForm(current => ({ ...current, searching: false, candidates: found.items }));
    } catch (failure) {
      setForm(current => ({ ...current, searching: false, error: failure.message }));
    }
  }

  function pick(candidate) {
    setForm(current => ({ ...current, page: candidate.page, quote: candidate.quote }));
    setTarget({ page: candidate.page, quote: candidate.quote });
  }

  return <div className="split">
    <div className="split-left">
      <div className="doc-nav">
        <div><strong>第 {doc.position} / {doc.total} 份</strong> <Tag>{STRATA[doc.stratum] || doc.stratum}</Tag>
          <small>{doc.security_name}（{doc.security_code}）· {doc.title}</small></div>
        <div className="row-gap">
          {doc.previous && <Button small href={`/evals/gold/${doc.previous}`}>上一份</Button>}
          <Button small href="/evals/gold">回清单</Button>
          {doc.next && <Button small variant={reviewed === cells.length ? "primary" : "default"} href={`/evals/gold/${doc.next}`}>下一份</Button>}
        </div>
      </div>
      <p className="plain-note">已核 {reviewed} / {cells.length} 格。点一格，右边翻到它的原句（黄框）。值、原句、页码都对点“确认”；
        有一样不对点“改正”。空着的格要在原件里确认原文真的没写。</p>
      {error && <ErrorNote>{error}</ErrorNote>}
      <ul className="cell-list">{cells.map(cell => {
        const shown = shownCell(cell);
        const state = cell.review?.action === "correct" ? "changed" : cell.review ? "done" : "";
        return <li key={cell.field} className={`cell-item ${state} ${active === cell.field ? "active" : ""}`} onClick={() => focus(cell)}>
          <div className="cell-head">
            <span className="cell-name">{cell.label}</span>
            <span className={`cell-value ${shown ? "" : "empty-value"}`}>{shown ? shown.value : "（空：原文没写）"}</span>
            <span className="cell-actions" onClick={event => event.stopPropagation()}>
              {cell.review?.action === "confirm" && <Tag tone="good">已确认</Tag>}
              {cell.review?.action === "correct" && <Tag tone="warn">已改正</Tag>}
              <Button small variant={cell.review ? "default" : "primary"} disabled={busy} onClick={() => save(cell.field, { action: "confirm" })}>确认</Button>
              <Button small disabled={busy} onClick={() => startEdit(cell)}>改正</Button>
            </span>
          </div>
          {shown && <div className="cell-quote">第 {shown.page ?? "?"} 页：{shown.quote || "（没有原句）"}</div>}
          {cell.review?.action === "correct" && <div className="cell-quote">预填的是：{cell.prefill ? cell.prefill.value : "（空）"}{cell.review.note ? `　理由：${cell.review.note}` : ""}</div>}
          {editing === cell.field && <div className="cell-form" onClick={event => event.stopPropagation()}>
            <label className="row-gap"><input type="checkbox" checked={form.empty} onChange={event => setForm({ ...form, empty: event.target.checked })} />
              这一格应为空（原文没写）</label>
            {!form.empty && <>
              <label className="field"><span className="field-label">对的值（照原文抄）{HINTS[cell.field] ? `，${HINTS[cell.field]}` : ""}</span>
                <span className="row-gap"><input type="text" value={form.value} onChange={event => setForm({ ...form, value: event.target.value })} style={{ flex: 1 }} />
                  <Button small disabled={form.searching || !form.value.trim()} onClick={locate}>{form.searching ? "在找…" : "在原文里找这个值"}</Button></span></label>
              {form.candidates && (form.candidates.length
                ? <ul className="candidates" aria-label="原文里出现的地方">{form.candidates.map((candidate, index) =>
                  <li key={index} className={candidate.page === form.page && candidate.quote === form.quote ? "picked" : ""}
                    onClick={() => pick(candidate)}>第 {candidate.page} 页：{candidate.quote}</li>)}</ul>
                : <div className="plain-note">原文里没找到这个写法。检查数字、逗号、单位是不是和原文一样，或者手工填下面的页码和原句。</div>)}
              <div className="row-gap">
                <label className="field"><span className="field-label">页码</span>
                  <input type="number" min={1} value={form.page} style={{ width: "5rem" }}
                    onChange={event => setForm({ ...form, page: event.target.value ? Number(event.target.value) : "" })} /></label>
                <label className="field" style={{ flex: 1 }}><span className="field-label">原句（点上面的候选自动填）</span>
                  <textarea value={form.quote} onChange={event => setForm({ ...form, quote: event.target.value })} /></label>
              </div>
            </>}
            <label className="field"><span className="field-label">理由（改过的格写一句为什么）</span>
              <input type="text" value={form.note} onChange={event => setForm({ ...form, note: event.target.value })} /></label>
            {form.error && <ErrorNote>{form.error}</ErrorNote>}
            <div className="row-gap">
              <Button variant="primary" disabled={busy} onClick={() => save(cell.field, {
                action: "correct", value: form.empty ? null : form.value.trim(),
                page: form.empty ? null : form.page || null, quote: form.empty ? null : form.quote, note: form.note,
              })}>保存改正</Button>
              <Button variant="ghost" onClick={() => setEditing(null)}>取消</Button>
            </div>
          </div>}
        </li>;
      })}</ul>
      {reviewed === cells.length && <div className="ok-note">这一份八格都核过了。
        {doc.next ? <> <Link href={`/evals/gold/${doc.next}`}>去下一份</Link></> : <> 这是最后一份，<Link href="/evals/gold">回清单看结果</Link>。</>}</div>}
    </div>
    <div className="split-right">
      <PdfPanel announcementId={doc.announcement_id} target={target} />
    </div>
  </div>;
}
