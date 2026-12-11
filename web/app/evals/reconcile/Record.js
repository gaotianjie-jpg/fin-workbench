"use client";

import { useState } from "react";
import { Button } from "../../../components/ui";
import { api } from "../../../lib/client";

// 把对表的一致比例登记成这一课的效果数字。
export default function Record({ batchId, disabled }) {
  const [state, setState] = useState("");
  async function record() {
    setState("busy");
    try {
      await api(`/evals/reconcile/${batchId}/record`, { method: "POST", body: {} });
      setState("done");
    } catch (failure) {
      setState(failure.message);
    }
  }
  return <span className="row-gap">
    {state && state !== "busy" && state !== "done" && <small className="bad">{state}</small>}
    <Button variant="primary" disabled={disabled || state === "busy"} onClick={record}>{state === "done" ? "已登记" : "登记一致比例"}</Button>
  </span>;
}
