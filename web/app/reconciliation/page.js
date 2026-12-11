import Link from "next/link";
import { Card, DataTable, EmptyState, ErrorNote, PageHeader, Pagination, Stat, StatGrid } from "../../components/ui";
import { formatNumber, formatTime } from "../../lib/format";
import { exportHref, fields, originalHref, reportHref } from "../../lib/reconciliation";
import { readBackend, workbenchContext } from "../../lib/server";
import Review from "./Review";

const size = 25;

export default async function Reconciliation({ searchParams }) {
  const query = await searchParams;
  const page = Math.max(1, Math.min(1000000, Number.parseInt(query.page, 10) || 1));
  const status = ["matched", "different", "ours_only", "theirs_only"].includes(query.status) ? query.status : "";
  const params = new URLSearchParams({offset: String((page - 1) * size), limit: String(size)});
  if (status) params.set("status", status);
  if (/^[0-9]+$/.test(query.run || "")) params.set("run", query.run);
  let report;
  try {
    report = await readBackend("/reconciliation?" + params, {timeout: 15000});
  } catch (err) {
    return <><PageHeader title="第二来源对账" /><ErrorNote>{err.message}</ErrorNote></>;
  }
  const {run, stats, items, labels, reasons} = report;
  if (!run) return <><PageHeader title="第二来源对账" /><EmptyState>当前时点还没有可读的对账批次。</EmptyState></>;
  const {asOf} = await workbenchContext();
  const columns = [
    {key:"code", title:"证券 / 公告日", render:r => <>{r.code}<small>{r.report_day}</small></>},
    {key:"status", title:"对账结果", render:r => <>{labels[r.status]}<small>
      {r.status === "matched" && !r.comparison.fields.length ? "只核公告存在" : null}
    </small></>},
    {key:"source", title:"我方原件", render:r => r.announcement_ids.length
      ? r.announcement_ids.map(id => <div key={id}><Link href={originalHref(id)}>{id}</Link></div>)
      : <span>我方无原件</span>},
    {key:"fields", title:"两侧数字（我方 / 对方）", render:r => <>
      {r.comparison.fields.map((p,i) => <div key={i} className={p.equal ? "" : "bad"}>
        {fields[p.field]} {p.ours} / {p.theirs}
      </div>)}
      {r.comparison.plans.length > 0 && <details><summary>对方方案（{r.comparison.source_rows}）</summary>
        {r.comparison.plans.map((p,i) => <div key={i}><strong>{p.plan || "起始日未知"} · {p.stage || "进度未知"}</strong>
          {Object.entries(p.values).map(([k,v]) => <small key={k}>{fields[k]} {v}</small>)}</div>)}
      </details>}
    </>},
    {key:"reason", title:"核对后的原因", render:r => r.status === "matched" ? "—" : asOf
      ? reasons[r.reason] || "待核对"
      : <Review run={run.id} code={r.code} day={r.report_day} reason={r.reason} reasons={reasons}/>},
  ];
  return <>
    <PageHeader title="第二来源对账" note={run.start_date + " 至 " + run.end_date + " · 巨潮与东方财富 · 批次 " + run.id}>
      <a className="button" href={exportHref(run.id)} download>导出数据来源对账报告</a>
    </PageHeader>
    <Card title="一致的比例" note={report.rule}>
      <StatGrid>
        <Stat label="两个来源一致" value={formatNumber(stats.rate, 4)} unit="%" hint={stats.counts.matched + " / " + stats.total + " 个证券日"}/>
        <Stat label="只核存在的一致" value={formatNumber(stats.presence_only)} unit="个证券日" />
        <Stat label="实际比较数字" value={formatNumber(stats.fields)} unit="项" hint={stats.checked + " 个证券日"} />
      </StatGrid>
    </Card>
    <Card title="对账明细" note={"东方财富完整快照 " + run.source.rows + " 行，" + run.source.codes + " 只证券。文件留存时刻 " + formatTime(run.observed_at) + "。"}>
      <div className="page-actions">
        <Link className={"button " + (!status ? "primary" : "")} href={reportHref(run.id)}>全部 {stats.total}</Link>
        {Object.entries(labels).map(([k,v]) =>
          <Link className={"button " + (k === status ? "primary" : "")} key={k} href={reportHref(run.id,k)}>{v} {stats.counts[k]}</Link>)}
      </div>
      <DataTable columns={columns} rows={items} rowKey={r => r.code + r.report_day} empty="这一类没有证券日。"/>
      <Pagination page={page} pageSize={size} total={status ? stats.counts[status] : stats.total}
        hrefFor={p => reportHref(run.id,status,p)} />
    </Card>
    <Card title="人工归因" note="查看原件后可在明细中记录原因。">
      <p>{Object.entries(reasons).map(([k,v]) => v + " " + stats.reasons[k]).join(" · ")}
        {" · 待核对 " + (stats.total - stats.counts.matched - Object.values(stats.reasons).reduce((a,b) => a+b, 0))}</p>
    </Card>
  </>;
}
