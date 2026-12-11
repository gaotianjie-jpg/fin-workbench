import Link from "next/link";
import { Card, DataTable, ErrorNote, PageHeader, Stat, StatGrid, Tag } from "../../../components/ui";
import { formatDate } from "../../../lib/format";
import { readBackend } from "../../../lib/server";
import { STRATA } from "../_components/format";
import Finish from "./Finish";

export default async function Page() {
  let summary;
  try {
    summary = await readBackend("/evals/gold", { timeout: 8000 });
  } catch (error) {
    return <><PageHeader title="金标核定" /><ErrorNote>{error.message}</ErrorNote></>;
  }
  const next = summary.docs.find(doc => doc.prefilled && doc.reviewed < 8);
  return <>
    <PageHeader title="金标核定" note="全课唯一一次亲手核答案：20 份，每份 8 格。预填的答案里埋了几处错，核完告诉你找出了几个。">
      {next && <Link className="button primary" href={`/evals/gold/${next.announcement_id}`}>{summary.reviewed_cells ? "接着核" : "开始核"}</Link>}
    </PageHeader>
    {summary.total_docs === 0 && <ErrorNote>金标还没抽。请主控跑 make lesson-03-prepare 和 make lesson-03-setup。</ErrorNote>}
    <StatGrid>
      <Stat label="已核的格" value={`${summary.reviewed_cells} / ${summary.total_cells}`} tone={summary.complete ? "good" : undefined} />
      <Stat label="改动的格" value={summary.corrected_cells} />
      <Stat label="核定用时" value={summary.minutes} unit={summary.minutes == null ? "" : "分钟"} hint="两次点击隔 5 分钟以上的不计" />
      <Stat label="埋的错例" value={summary.traps ? `找出 ${summary.traps.found} / ${summary.traps.planted}` : "核完才揭晓"}
        tone={summary.traps ? (summary.traps.found === summary.traps.planted ? "good" : "warn") : undefined} />
    </StatGrid>
    <Finish complete={summary.complete} traps={summary.traps} />
    <Card title="20 份金标" note="按层分层随机抽的。点任意一份进去核；核过的可以回去再改，以最后一次为准，每次改动都留记录。">
      <DataTable rowKey="announcement_id" rows={summary.docs} empty="还没有金标。" columns={[
        { key: "ordinal", title: "序号", width: "3rem", render: row => row.ordinal + 1 },
        { key: "stratum", title: "层", render: row => STRATA[row.stratum] || row.stratum },
        { key: "name", title: "公司", render: row => <>{row.security_name}<small>{row.security_code}</small></> },
        { key: "title", title: "公告", render: row => row.prefilled
          ? <Link href={`/evals/gold/${row.announcement_id}`}>{row.title}</Link> : <>{row.title}<small>还没有预填答案</small></> },
        { key: "date", title: "挂网", render: row => formatDate(row.announced_at) },
        { key: "reviewed", title: "已核", align: "right", render: row => row.reviewed === 8
          ? <Tag tone="good">8 / 8</Tag> : `${row.reviewed} / 8` },
        { key: "corrected", title: "改动", align: "right" },
      ]} />
    </Card>
  </>;
}
