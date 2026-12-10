import { Card, DataTable, PageHeader, Stat, StatGrid, Tag } from "../../components/ui";
import { formatMs, formatNumber, formatTime, formatUsd } from "../../lib/format";
import { readBackendOr } from "../../lib/server";

export default async function Page() {
  const [stats, calls, feedback] = await Promise.all([
    readBackendOr("/llm/stats", { items: [] }), readBackendOr("/llm/calls?limit=20", { items: [] }),
    readBackendOr("/feedback?limit=1", { summary: null }),
  ]);
  const summary = feedback.summary;
  return <>
    <PageHeader title="账本、评测和运维" note="预测账本和评测实验室从第 3 课起陆续上线；模型调用和判定汇总现在就能看。" />
    <Card title="对 / 错判定汇总" note="采纳率 = 最新判定为“对”的对象字段数 ÷ 判定过的对象字段数。">
      <StatGrid>
        <Stat label="采纳率" value={summary?.adoption_rate == null ? null : formatNumber(summary.adoption_rate * 100, 1)} unit={summary?.adoption_rate == null ? "" : "%"} />
        <Stat label="判定过的对象字段" value={summary ? formatNumber(summary.judged, 0) : null} hint={summary ? `共点了 ${summary.clicks} 次` : ""} />
        <Stat label="判对" value={summary ? formatNumber(summary.right, 0) : null} tone="good" />
        <Stat label="判错" value={summary ? formatNumber(summary.wrong, 0) : null} tone="bad" />
      </StatGrid>
    </Card>
    <Card title="模型调用汇总" note="按用途、路由、实际模型分组。首字延迟只有流式调用才量得到。">
      <DataTable rowKey={row => `${row.purpose}/${row.route}/${row.model}`} rows={stats.items} empty="还没有模型调用记录。" columns={[
        { key: "purpose", title: "用途" }, { key: "route", title: "路由" }, { key: "model", title: "实际模型" },
        { key: "calls", title: "次数", align: "right", render: row => `${row.ok} / ${row.calls}` },
        { key: "cost_avg", title: "单次费用", align: "right", render: row => formatUsd(row.cost_avg) },
        { key: "cost_total", title: "合计", align: "right", render: row => formatUsd(row.cost_total) },
        { key: "ttft", title: "首字延迟 中位 / 95 分位", align: "right", render: row => `${formatMs(row.ttft_ms_p50)} / ${formatMs(row.ttft_ms_p95)}` },
        { key: "total", title: "总耗时 中位 / 95 分位", align: "right", render: row => `${formatMs(row.total_ms_p50)} / ${formatMs(row.total_ms_p95)}` },
      ]} />
    </Card>
    <Card title="最近 20 次模型调用">
      <DataTable rows={calls.items} empty="还没有模型调用记录。" columns={[
        { key: "created_at", title: "时间", render: row => formatTime(row.created_at) },
        { key: "purpose", title: "用途" }, { key: "route", title: "路由" },
        { key: "tokens", title: "输入 / 输出 / 其中思考", align: "right", render: row => `${row.input_tokens ?? "—"} / ${row.output_tokens ?? "—"} / ${row.reasoning_tokens ?? "—"}` },
        { key: "cost_usd", title: "费用", align: "right", render: row => formatUsd(row.cost_usd) },
        { key: "ttft_ms", title: "首字延迟", align: "right", render: row => formatMs(row.ttft_ms) },
        { key: "total_ms", title: "总耗时", align: "right", render: row => formatMs(row.total_ms) },
        { key: "status", title: "状态", render: row => row.status === "ok" ? <Tag tone="good">成功</Tag> : <Tag tone="bad">{row.status}</Tag> },
      ]} />
    </Card>
  </>;
}
