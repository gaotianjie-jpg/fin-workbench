import Link from "next/link";
import { Card, DataTable, ErrorNote, PageHeader, Pagination, Stat, StatGrid } from "../../components/ui";
import { formatNumber } from "../../lib/format";
import { readBackend } from "../../lib/server";
import Verify from "./Verify";

export default async function Archive({ searchParams }) {
  const page = Math.max(1, parseInt((await searchParams).page, 10) || 1);
  let data;
  try { data = await readBackend(`/archive?offset=${30*(page-1)}`); }
  catch (error) { return <ErrorNote>{error.message}</ErrorNote>; }
  const sum = key => data.years.reduce((n, row) => n + Number(row[key] ?? 0), 0);
  const docs = sum("inspected_docs");
  return <>
    <PageHeader title="回购原件归档" note={data.replay ? "回放只显示当时已经盘点确认的文件。" : "公告按编号计数，磁盘空间按年份和校验码去重。"}>
      <Link className="button" href="/reconciliation">看第二来源对账</Link>
      <Link className="button" href="/parsing">对比解析工具</Link>
    </PageHeader>
    <StatGrid>
      <Stat label="已归档 / 公告总数" value={`${formatNumber(sum("archived"))} / ${formatNumber(sum("total"))}`} />
      <Stat label="已盘点文件占用" value={docs ? formatNumber(sum("bytes") / 2 ** 30, 3) : null} unit="GiB" hint={`已读 ${formatNumber(sum("inspected_files"))} 个物理文件`} />
      <Stat label="整份抽不出文字" value={docs ? formatNumber(sum("scanned")) : null} unit="份" hint={`已检查 ${formatNumber(docs)} 份公告，按公告编号计数`} />
    </StatGrid>
    <Card title="按挂网年份"><DataTable rows={data.years} rowKey="year" columns={[
      {key:"year",title:"年份"}, {key:"total",title:"目录公告"}, {key:"archived",title:"已归档"},
      {key:"inspected_docs",title:"已盘点公告"}, {key:"bytes",title:"已盘点字节",render:r=>formatNumber(r.bytes,0)},
      {key:"scanned",title:"无可抽文字",render:r=>r.inspected_docs ? r.scanned : "—"}
    ]}/></Card>
    <Verify replay={data.replay}/>
    <Card title="下载失败清单" note="显示下载器已记录且仍未补齐的故障；排队等下载的公告另计。">
      <DataTable rows={data.failures} rowKey={r=>r.announcement_id+r.reason} empty="尚无已记录、待补的下载失败。" columns={[
        {key:"announcement_id",title:"公告编号", render:r=><Link href={`/events/${r.announcement_id}`}>{r.announcement_id}</Link>},
        {key:"security_code",title:"证券"}, {key:"reason",title:"下载器记录的原因"}
      ]}/>{(page>1 || data.more_failures) && <Pagination page={page} hasMore={data.more_failures} hrefFor={p=>`/archive?page=${p}`}/>}
    </Card>
    <Card title="目录总数核对" note="沪、深、北三板块都有记录才计入天数。每个板块用最后一次核对；同日一多一少也算有差额。">
      {data.audit.days ? <p>核对 {data.audit.days} 天，有差额 {data.audit.different} 天。接口减库内的净差额为 {data.audit.net_gap} 条。</p>
        : <p>当前时点缺少三个板块齐全的目录核对记录。</p>}
      {data.audit.partial>0 && <p>另有 {data.audit.partial} 天只核对了部分板块。</p>}
    </Card>
  </>;
}
