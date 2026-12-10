import Link from "next/link";
import { Card, DataTable, ErrorNote, PageHeader, Stat, StatGrid } from "../../../components/ui";
import { formatTime } from "../../../lib/format";
import { readBackend } from "../../../lib/server";

const ranked = [{ key: "name", title: "" }, { key: "count", title: "条数", align: "right" }];

export default async function Page() {
  let pool;
  try {
    pool = await readBackend("/evals/pool", { timeout: 8000 });
  } catch (error) {
    return <><PageHeader title="待审池" /><ErrorNote>{error.message}</ErrorNote></>;
  }
  return <>
    <PageHeader title="待审池"
      note="任何人在网页上对一个字段点了“错”，就进到这里：哪份公告、哪一格、当时的值、用的哪版提示词和哪个模型、谁点的。确认是真错的，进错例、进下一版考题的候选。" />
    <StatGrid>
      <Stat label="现在是“错”的格" value={pool.wrong} tone={pool.wrong ? "bad" : undefined} hint="每个（公告，字段）只算最新一次判定" />
      <Stat label="判过的格" value={pool.judged} />
      <Stat label="判错比例" value={pool.judged ? `${(100 * pool.wrong / pool.judged).toFixed(1)}%` : null} />
    </StatGrid>
    <div className="split">
      <Card title="按字段"><DataTable rowKey="name" rows={pool.by_field} columns={ranked} empty="还没有人点过错。" /></Card>
      <Card title="按原因"><DataTable rowKey="name" rows={pool.by_reason} columns={ranked} empty="还没有人点过错。" /></Card>
    </div>
    <Card title="按提示词版本和模型"><DataTable rowKey="name" rows={pool.by_version} columns={ranked} empty="还没有人点过错。" /></Card>
    <Card title="最近点错的" note="新的在前。点公告进核验页，翻到原件核对。">
      <DataTable rows={pool.items} empty="还没有人点过错。在核验页或“对表”里对一格点“错”，它就出现在这里。" columns={[
        { key: "created_at", title: "时间", render: row => formatTime(row.created_at) },
        { key: "title", title: "公告", render: row => <Link href={`/events/${row.announcement_id}`}>{row.security_name ? `${row.security_name} · ` : ""}{row.title || row.announcement_id}</Link> },
        { key: "label", title: "字段" },
        { key: "value", title: "当时的值", render: row => row.value ?? "（空）" },
        { key: "version", title: "提示词 / 模型", render: row => <>{row.prompt_version || "—"}<small>{row.model || "没记模型"}</small></> },
        { key: "note", title: "原因", render: row => row.note || "—" },
        { key: "who", title: "谁点的 / 在哪点的", render: row => <>{row.role}<small>{row.source}</small></> },
      ]} />
    </Card>
  </>;
}
