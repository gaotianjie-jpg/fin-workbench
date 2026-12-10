"use client";

import { useState } from "react";
import { api } from "../../lib/client";

// "对 / 错"按钮。点一下就记一条反馈（POST /feedback），再点另一个就是改判。
//   <Verdict objectType="buyback_event_field" objectId="1221778728" field="amount_upper"
//            context={{ prompt_version: "ref" }} />
export function Verdict({ objectType, objectId, field = "", context, initial = null, onChange }) {
  const [verdict, setVerdict] = useState(initial);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function judge(next) {
    if (busy || next === verdict) return;
    setBusy(true);
    setError("");
    try {
      await api("/feedback", { method: "POST", body: {
        object_type: objectType, object_id: String(objectId), field, verdict: next, context: context || {},
      } });
      setVerdict(next);
      onChange?.(next);
    } catch (failure) {
      setError(failure.message);
    } finally {
      setBusy(false);
    }
  }

  return <span className="verdict" role="group" aria-label="判定对错">
    <button type="button" className={verdict === "right" ? "right on" : "right"} disabled={busy}
      aria-pressed={verdict === "right"} onClick={event => { event.stopPropagation(); judge("right"); }}>对</button>
    <button type="button" className={verdict === "wrong" ? "wrong on" : "wrong"} disabled={busy}
      aria-pressed={verdict === "wrong"} onClick={event => { event.stopPropagation(); judge("wrong"); }}>错</button>
    {error && <small className="bad" role="alert">{error}</small>}
  </span>;
}
