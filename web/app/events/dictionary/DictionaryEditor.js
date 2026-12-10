"use client";

import { useMemo, useState } from "react";
import { Card, ErrorNote, Tag } from "../../../components/ui";
import { api } from "../../../lib/client";
import { CHOICE_FIELDS, dictionaryMarkdown, kindLabel, sameSpec, specProblem } from "../../../lib/buyback";
import { formatTime } from "../../../lib/format";

const today = () => new Date(Date.now() + 8 * 3600 * 1000).toISOString().slice(0, 10);
const clone = value => JSON.parse(JSON.stringify(value));

// 字段字典编辑器：左边改定义和选项，右边是历史版本。学员第一次打开时载入建议初稿。
export default function DictionaryEditor({ initial }) {
  const saved = initial.versions.filter(item => item.source === "db");
  const start = saved[0] || initial.versions.find(item => item.version === "ref-options");
  const [versions, setVersions] = useState(initial.versions);
  const [bindings, setBindings] = useState(initial.bindings);
  const [base, setBase] = useState(start); // 正在它上面改的那一版
  const [spec, setSpec] = useState(clone(start.spec));
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState({ tone: "", text: "" });

  const unchanged = base.source === "db" && sameSpec(spec, base.spec);
  const problem = specProblem(spec);
  const sheet = useMemo(() => dictionaryMarkdown({ version: unchanged ? base.version : "（未保存）", spec, date: today(), note: base.note }), [spec, base, unchanged]);

  function patchField(name, change) {
    setSpec({ fields: { ...spec.fields, [name]: { ...spec.fields[name], ...change } } });
    setMessage({ tone: "", text: "" });
  }
  function patchOption(name, index, text) {
    patchField(name, { options: spec.fields[name].options.map((option, at) => at === index ? text : option) });
  }
  function setKind(name, kind) {
    const suggested = initial.suggested.fields[name];
    patchField(name, kind === "choice"
      ? { kind, options: spec.fields[name].options?.length ? spec.fields[name].options : [...suggested.options], multiple: spec.fields[name].multiple ?? suggested.multiple }
      : { kind: "text" });
  }
  function load(item) {
    setBase(item);
    setSpec(clone(item.spec));
    setMessage({ tone: "", text: "" });
  }

  async function save() {
    setBusy(true);
    setMessage({ tone: "", text: "" });
    try {
      const cleaned = { fields: Object.fromEntries(Object.entries(spec.fields).map(([name, field]) =>
        [name, field.kind === "choice" ? { ...field, options: field.options.map(option => option.trim()) } : field])) };
      const item = await api("/buyback/dictionaries", { method: "POST", body: { spec: cleaned, note: note.trim() || null } });
      const listed = await api("/buyback/dictionaries");
      setVersions(listed.versions);
      setBindings(listed.bindings);
      setBase(item);
      setSpec(clone(item.spec));
      setNote("");
      setMessage({ tone: "good", text: `已保存为字典 ${item.version}。下一步去写提示词，写好保存时会自动配上这版字典。` });
    } catch (failure) {
      setMessage({ tone: "bad", text: failure.message });
    } finally {
      setBusy(false);
    }
  }

  function download() {
    const url = URL.createObjectURL(new Blob([sheet], { type: "text/markdown;charset=utf-8" }));
    Object.assign(document.createElement("a"), { href: url, download: `回购字段字典-${base.version}-${today()}.md` }).click();
    URL.revokeObjectURL(url);
  }

  const boundPrompts = version => Object.entries(bindings).filter(([, dictionary]) => dictionary === version).map(([prompt]) => prompt);
  return <div className="prompt-editor">
    <div className="prompt-write">
      <Card title={`正在 ${base.version} 的基础上改`} note={base.source === "db" ? "这是你保存过的版本。" : base.version === "ref-options" ? "这是建议初稿：三格都改成了固定选项。增删改之后保存成你的第一版。" : "这是底座原样的版本：三格都抄原文用词。"}>
        {Object.entries(spec.fields).map(([name, field]) => <div key={name} className="dict-field">
          <div className="dict-head"><b>{field.label}</b> <code>{name}</code> <Tag tone={field.kind === "choice" ? "info" : "neutral"}>{kindLabel(field)}</Tag></div>
          <label className="field wide"><span className="field-label">定义：这一格填什么</span>
            <textarea rows={2} value={field.definition} maxLength={500} onChange={event => patchField(name, { definition: event.target.value })} /></label>
          {CHOICE_FIELDS.includes(name) && <div className="dict-choice">
            <label>填法 <select value={field.kind} onChange={event => setKind(name, event.target.value)}>
              <option value="choice">只能从给定选项里选</option><option value="text">抄原文用词（不推荐，统计时会散成很多种写法）</option></select></label>
            {field.kind === "choice" && <>
              <label>能选几个 <select value={field.multiple ? "many" : "one"} onChange={event => patchField(name, { multiple: event.target.value === "many" })}>
                <option value="one">单选</option><option value="many">可多选</option></select></label>
              <div className="dict-options">{field.options.map((option, index) => <span key={index} className="dict-option">
                <input value={option} maxLength={30} aria-label={`${field.label}选项 ${index + 1}`} onChange={event => patchOption(name, index, event.target.value)} />
                <button type="button" title="删掉这个选项" aria-label={`删掉选项 ${option}`} onClick={() => patchField(name, { options: field.options.filter((_, at) => at !== index) })}>×</button></span>)}
                <button type="button" className="button small" onClick={() => patchField(name, { options: [...field.options, ""] })}>＋ 加一个选项</button></div>
            </>}
          </div>}
        </div>)}
        <div className="prompt-save">
          <input type="text" value={note} onChange={event => setNote(event.target.value)} maxLength={200} placeholder="这一版改了什么（选填）" aria-label="版本备注" />
          <button type="button" className="button primary" disabled={busy || unchanged || !!problem} onClick={save}>{busy ? "保存中…" : "保存成新版本"}</button>
        </div>
        {problem && <ErrorNote>{problem}</ErrorNote>}
        {message.text && <div className={message.tone === "good" ? "ok-note" : "error-note"} role="status">{message.text}</div>}
      </Card>
    </div>
    <div className="prompt-side">
      <div className="field-label">字典的版本</div>
      <ul className="version-list">{versions.map(item => <li key={item.version} className={base.version === item.version ? "active" : undefined}>
        <button type="button" onClick={() => load(item)}>
          <b>{item.version}</b>
          <span className={`tag tag-${item.source === "db" ? "info" : "neutral"}`}>{item.source === "db" ? "网页保存" : "系统自带"}</span>
          <small>{item.note || ""}{item.created_at ? " · " + formatTime(item.created_at) : ""}
            {boundPrompts(item.version).length > 0 ? ` · 配它的提示词：${boundPrompts(item.version).join("、")}` : ""}</small>
        </button></li>)}</ul>
      <div className="diff-head"><span className="field-label">这一课要交的字段字典</span>
        <span><button type="button" className="button small ghost" onClick={() => navigator.clipboard.writeText(sheet)}>复制</button>{" "}
          <button type="button" className="button small" onClick={download}>下载 Markdown</button></span></div>
      <pre className="diff" style={{ padding: ".6rem .8rem" }}>{sheet}</pre>
    </div>
  </div>;
}
