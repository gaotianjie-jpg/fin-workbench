"use client";

import { useState } from "react";
import { api } from "../../lib/client";

export function useAction(initial, endpoint) {
  const [data, setData] = useState(initial), [busy, setBusy] = useState(false);
  const [message, setMessage] = useState(""), [error, setError] = useState("");
  async function act(path, options, done) {
    setBusy(true); setError(""); setMessage("");
    try {
      const result = await api("/predict/" + path, options);
      setMessage(done?.(result) || "");
      setData(await api("/predict/" + endpoint));
    } catch (e) { setError(e.message); }
    finally { setBusy(false); }
  }
  return { data, busy, message, error, act };
}
