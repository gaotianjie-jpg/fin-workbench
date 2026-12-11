"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { api } from "../../lib/client";

export default function Review({ run, code, day, reason, reasons }) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function save(event) {
    const next = event.target.value;
    if (!next) return;
    setBusy(true);
    setError("");
    try {
      await api("/reconciliation/reviews", { method: "POST", body: {run, code, day, reason: next} });
      router.refresh();
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }
  return <>
    <select value={reason || ""} onChange={save} disabled={busy} aria-label={code + " 差异原因"}>
      <option value="" disabled>待核对</option>
      {Object.entries(reasons).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
    </select>
    {error && <small role="alert">{error}</small>}
  </>;
}
