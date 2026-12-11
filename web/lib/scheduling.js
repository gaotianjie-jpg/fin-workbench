export const labels = {
  catalog: "抓目录", pdfs: "下载回购原件", parse: "解析", extract: "抽取", store: "入库",
  settle: "到期结算", reconcile: "对账", idempotency: "同日连跑两遍", backup: "备份",
  "restore-drill": "删演练库再恢复", "backup-clean": "清理本课备份和演练库",
};
export const states = {
  running: "执行中", success: "完成", skipped: "跳过", failed: "失败", alert: "最终失败并告警",
  up_for_retry: "等待重试", deferred: "等待触发", restarting: "重新启动", removed: "已移除",
  queued: "排队中", scheduled: "待调度", upstream_failed: "上游失败", pending: "待执行",
};
export const modes = { archive: "归档", outage: "模拟断网", live: "实时来源" };
export const dailySteps = ["catalog", "pdfs", "parse", "extract", "store", "settle", "reconcile"];

export function groupRuns(runs, logs) {
  const groups = new Map(runs.map(r => [r.run_id, { ...r, logs: [] }]));
  for (const log of logs) {
    if (!groups.has(log.run_id)) groups.set(log.run_id, { ...log, logs: [] });
    groups.get(log.run_id).logs.push(log);
  }
  return [...groups.values()].map(group => {
    const entries = group.logs.sort((a,b) => b.id - a.id);
    const last = entries[0];
    return { ...group, day: group.day || last?.day, mode: group.mode || last?.mode,
      slot: group.slot || last?.slot, stamp: last?.recorded_at || group.start_date,
      title: dailySteps.includes(last?.step) || !last ? "每日任务链" : labels[last.step] };
  }).sort((a,b) => (Date.parse(b.stamp) || 0) - (Date.parse(a.stamp) || 0));
}
export function operationRequest(action, day, mode, slot) {
  return {
    path: action === "run" ? "/scheduling/runs" : "/scheduling/actions/" + action,
    options: { method: "POST", body: { day, mode, slot } },
  };
}
