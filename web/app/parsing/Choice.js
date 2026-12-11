"use client";

import { useState } from "react";
import { Button, ErrorNote, Field } from "../../components/ui";
import { api } from "../../lib/client";

export default function Choice({ current, replaying }) {
  const [engine, setEngine] = useState(current.engine);
  const [message, setMessage] = useState(current.created_at ? "已保存默认解析器" : "当前使用系统初始值");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(event) {
    event.preventDefault();
    setError(""); setBusy(true);
    try {
      const result = await api("/parsing/choice", { method: "POST", body: { engine } });
      setMessage(`已保存默认解析器 ${result.engine === "docling" ? "Docling" : "pdfplumber"}`);
    } catch (err) { setError(err.message); }
    finally { setBusy(false); }
  }
  return <form onSubmit={submit}>
    <Field label="默认解析器">
      <select value={engine} onChange={event => setEngine(event.target.value)} disabled={replaying}>
        <option value="pdfplumber">pdfplumber</option><option value="docling">Docling</option>
      </select>
    </Field>
    <Button variant="primary" type="submit" disabled={busy || replaying}>保存选择</Button>
    <span role="status"> {replaying ? "正在回放" : message}</span>
    {error && <ErrorNote>{error}</ErrorNote>}
  </form>;
}
