"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "../../lib/client";
import { diffLines, diffSummary } from "../../lib/diff";
import { formatTime } from "../../lib/format";

// 提示词编辑器：左边写，右边看历史版本和差异，保存成新版本（不覆盖旧的）。
//   <PromptEditor name="buyback_extract" onSaved={version => ...} />
// 草稿存在浏览器里，刷新不丢；保存走 POST /prompts/{name}。
// incoming={{ text, nonce }}：外面（比如四块填写引导）把一段文字放进编辑区，nonce 变了才放。
// ownOnly：打开时只把网页上保存过的最新版载入编辑区，不拿仓库里的参考版预填（学员要自己写的提示词用）。
export function PromptEditor({ name, onSaved, incoming, ownOnly = false }) {
  const draftKey = `wb_prompt_draft_${name}`;
  const [versions, setVersions] = useState(null);
  const [draft, setDraft] = useState("");
  const [note, setNote] = useState("");
  const [against, setAgainst] = useState(null); // { version, body }
  const [message, setMessage] = useState({ tone: "", text: "" });
  const [busy, setBusy] = useState(false);

  const open = useCallback(async version => {
    try {
      const item = await api(`/prompts/${name}/${encodeURIComponent(version)}`);
      setAgainst({ version, body: item.body });
      return item.body;
    } catch (failure) {
      setAgainst({ version, body: "" });
      setMessage({ tone: "warn", text: failure.message });
      return "";
    }
  }, [name]);

  const refresh = useCallback(async () => {
    const listed = (await api(`/prompts/${name}`)).versions;
    setVersions(listed);
    return listed;
  }, [name]);

  useEffect(() => {
    const stored = window.localStorage.getItem(draftKey);
    if (stored) setDraft(stored);
    refresh().then(async listed => {
      const latest = listed.find(item => !item.placeholder && (!ownOnly || item.source === "db"));
      if (!latest) return;
      const body = await open(latest.version);
      if (!stored) setDraft(body);
    }).catch(failure => setMessage({ tone: "bad", text: failure.message }));
  }, [draftKey, open, refresh, ownOnly]);

  function edit(text) {
    setDraft(text);
    window.localStorage.setItem(draftKey, text);
  }

  useEffect(() => {
    if (!incoming?.nonce) return;
    setDraft(incoming.text);
    window.localStorage.setItem(draftKey, incoming.text);
  }, [incoming?.nonce]); // eslint-disable-line react-hooks/exhaustive-deps

  async function save() {
    setBusy(true);
    setMessage({ tone: "", text: "" });
    try {
      const saved = await api(`/prompts/${name}`, { method: "POST", body: { body: draft, note: note.trim() || null } });
      window.localStorage.removeItem(draftKey);
      setNote("");
      setAgainst({ version: saved.version, body: saved.body });
      await refresh();
      setMessage({ tone: "good", text: `已保存为 ${saved.version}` });
      onSaved?.(saved.version);
    } catch (failure) {
      setMessage({ tone: "bad", text: failure.message });
    } finally {
      setBusy(false);
    }
  }

  const rows = useMemo(() => against ? diffLines(against.body, draft) : [], [against, draft]);
  const summary = diffSummary(rows);
  const unchanged = against && summary.added === 0 && summary.removed === 0;

  return <div className="prompt-editor">
    <div className="prompt-write">
      <label className="field wide"><span className="field-label">提示词正文（{draft.length} 字）</span>
        <textarea value={draft} onChange={event => edit(event.target.value)} spellCheck={false}
          placeholder="在这里写提示词：角色、规矩、边界反例、输出格式。" /></label>
      <div className="prompt-save">
        <input type="text" value={note} onChange={event => setNote(event.target.value)} maxLength={200}
          placeholder="这一版改了什么（选填）" aria-label="版本备注" />
        <button type="button" className="button primary" disabled={busy || !draft.trim() || unchanged} onClick={save}>
          {busy ? "保存中…" : "保存成新版本"}</button>
      </div>
      {message.text && <div className={message.tone === "good" ? "ok-note" : "error-note"} role="status">{message.text}</div>}
    </div>
    <div className="prompt-side">
      <div className="field-label">历史版本</div>
      {versions == null ? <div className="loading"><span className="spinner" aria-hidden="true" />加载中…</div>
        : versions.length === 0 ? <div className="empty">还没有版本，写好后点"保存成新版本"。</div>
        : <ul className="version-list">{versions.map(item =>
          <li key={item.version} className={against?.version === item.version ? "active" : undefined}>
            <button type="button" onClick={() => open(item.version)} disabled={item.placeholder}>
              <b>{item.version}</b>
              <span className={`tag tag-${item.source === "db" ? "info" : "neutral"}`}>{item.source === "db" ? "网页保存" : "仓库文件"}</span>
              {item.placeholder && <span className="tag tag-warn">还没写</span>}
              <small>{item.note || (item.placeholder ? "占位" : `${item.length} 字`)}
                {item.created_at ? " · " + formatTime(item.created_at) : ""}</small>
            </button>
          </li>)}</ul>}
      {against && <>
        <div className="diff-head">
          <span className="field-label">和 {against.version} 的差异</span>
          <span>{unchanged ? "没有改动" : <><b className="ok">+{summary.added}</b> <b className="bad">−{summary.removed}</b> 行</>}</span>
          <button type="button" className="button small ghost" onClick={() => edit(against.body)} disabled={unchanged}>把 {against.version} 载入编辑区</button>
        </div>
        <pre className="diff">{rows.map((row, index) =>
          <span key={index} className={`diff-${row.type}`}>{row.type === "add" ? "+ " : row.type === "del" ? "− " : "  "}{row.text}{"\n"}</span>)}</pre>
      </>}
    </div>
  </div>;
}
