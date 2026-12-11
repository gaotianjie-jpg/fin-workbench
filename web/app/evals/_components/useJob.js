"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../../../lib/client";

// 起一个后台任务并盯着它的进度。
//   const { job, busy, error, start } = useJob({ kind: "baseline", onDone: result => … });
//   start("/evals/baseline", { prompt_version: "v1" })
// 进页面时会接上同一类还在跑的任务（刷新页面不丢进度）。
export function useJob({ kind, onDone } = {}) {
  const [job, setJob] = useState(null);
  const [error, setError] = useState("");
  const [extra, setExtra] = useState(null);
  const timer = useRef(null);
  const done = useRef(onDone);
  done.current = onDone;

  const watch = useCallback(id => {
    clearTimeout(timer.current);
    const tick = async () => {
      try {
        const next = await api(`/evals/jobs/${id}`);
        setJob(next);
        if (next.status === "running") timer.current = setTimeout(tick, 1500);
        else if (next.status === "finished") done.current?.(next.result, next);
        else setError(next.error || "任务没跑完");
      } catch (failure) {
        setError(failure.message);
      }
    };
    tick();
  }, []);

  useEffect(() => {
    if (!kind) return undefined;
    let cancelled = false;
    api(`/evals/jobs?kind=${encodeURIComponent(kind)}`).then(found => {
      if (!cancelled && found.job?.status === "running") { setJob(found.job); watch(found.job.id); }
    }).catch(() => {});
    return () => { cancelled = true; clearTimeout(timer.current); };
  }, [kind, watch]);

  const start = useCallback(async (path, body) => {
    setError("");
    setExtra(null);
    try {
      const started = await api(path, { method: "POST", body });
      setExtra(started);
      if (started.job_id) { setJob({ id: started.job_id, status: "running", progress: {} }); watch(started.job_id); }
      return started;
    } catch (failure) {
      setError(failure.message);
      return null;
    }
  }, [watch]);

  return { job, busy: job?.status === "running", error, start, started: extra };
}

// 任务进度条：跑到哪一段、第几份。
export function JobProgress({ job, estimate }) {
  if (!job || job.status !== "running") return null;
  const { stage, done = 0, total = 0, note } = job.progress || {};
  const share = total ? Math.round(100 * done / total) : 0;
  return <div className="job-box" role="status">
    <div className="row-gap"><span className="spinner" aria-hidden="true" />
      <strong>{stage ? `正在跑：${stage}` : "正在准备…"}</strong>
      {total > 0 && <span>{done} / {total} 份</span>}
      {note && <span className="muted">{note}</span>}
    </div>
    <div className="progress"><span style={{ width: `${share}%` }} /></div>
    {estimate && <div className="plain-note">预计一共约 {estimate.seconds >= 90 ? `${(estimate.seconds / 60).toFixed(1)} 分钟` : `${Math.round(estimate.seconds)} 秒`}、
      {estimate.cost_usd < 0.01 ? "不到 0.01" : estimate.cost_usd.toFixed(2)} 美元（按{estimate.basis}估）。已经跑过的不会重跑。</div>}
  </div>;
}
