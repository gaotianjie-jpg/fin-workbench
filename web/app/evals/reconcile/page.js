import Link from "next/link";
import { Card, DataTable, EmptyState, ErrorNote, PageHeader, Stat, StatGrid, Tag } from "../../../components/ui";
import { readBackend } from "../../../lib/server";
import { percent, routeName } from "../_components/format";
import Record from "./Record";

export default async function Page() {
  let data;
  try {
    data = await readBackend("/evals/reconcile", { timeout: 10000 });
  } catch (error) {
    return <><PageHeader title="对表" /><ErrorNote>{error.message}</ErrorNote></>;
  }
  const header = <PageHeader title="对表"
    note="四种自动核查各自会出错，信它们几分，要拿人的判断来量：你对一批抽取结果逐格判对错，系统把你的判断和四种核查的结论并排。" />;
  if (!data.batch) return <>{header}<EmptyState>还没有跑过自动核查。先到“四种自动核查”页跑一批。</EmptyState></>;
  const { batch, docs, result } = data;
  const next = docs.find(doc => doc.extracted && doc.judged < 8);
  const total = docs.filter(doc => doc.extracted).length * 8;
  return <>
    {header}
    <Card title={`第 ${batch.batch_id} 批：${docs.length} 份公告`} note={`提示词 ${batch.prompt_version} · ${routeName(batch.route, batch.thinking)}。一份一份点进去判；判过的可以回去改，以最后一次为准。`}
      actions={next && <Link className="button primary" href={`/evals/reconcile/${batch.batch_id}/${next.announcement_id}`}>{result.human_cells ? "接着判" : "开始判"}</Link>}>
      <StatGrid>
        <Stat label="你判过的格" value={`${result.human_cells} / ${total}`} tone={result.human_cells >= total && total ? "good" : undefined} />
        <Stat label="其中判错的" value={result.wrong_cells} unit="格" />
        {result.judged_cells > result.human_cells && <Stat label="用金标答案代替的格" value={result.judged_cells - result.human_cells} hint="这批是金标，没点过的格按金标答案算" />}
      </StatGrid>
      <DataTable rowKey="announcement_id" rows={docs} columns={[
        { key: "name", title: "公司", render: row => <>{row.security_name}<small>{row.security_code}</small></> },
        { key: "title", title: "公告", render: row => row.extracted
          ? <Link href={`/evals/reconcile/${batch.batch_id}/${row.announcement_id}`}>{row.title}</Link> : <>{row.title}<small>这一份没抽成</small></> },
        { key: "judged", title: "已判", align: "right", render: row => row.judged >= 8 ? <Tag tone="good">8 / 8</Tag> : `${row.judged} / 8` },
      ]} />
    </Card>
    <Card title="四种核查和你一致的比例" note="一致 = 你判对它也放行，或你判错它也标可疑。不一致分两种：漏放（你判错、它放过）更危险，错数据直接流到下游；误报（你判对、它标可疑）浪费人的时间。"
      actions={<Record batchId={batch.batch_id} disabled={!result.judged_cells} />}>
      <DataTable rowKey="check" rows={result.rows} columns={[
        { key: "label", title: "核查", render: row => row.check === "any" ? <em>{row.label}</em> : <strong>{row.label}</strong> },
        { key: "judged", title: "对了表的格", align: "right" },
        { key: "rate", title: "和你一致", align: "right", render: row => <strong>{percent(row.rate)}</strong> },
        { key: "caught", title: "拦住的真错", align: "right" },
        { key: "missed", title: "漏放", align: "right", render: row => row.missed ? <Tag tone="bad">{row.missed} 格</Tag> : "0" },
        { key: "false_alarm", title: "误报", align: "right", render: row => row.false_alarm ? <Tag tone="warn">{row.false_alarm} 格</Tag> : "0" },
      ]} />
    </Card>
    <Card title={`不一致的逐条列出（${result.disagreements.length}）`} note="漏放排在前面。以你为准：能写成程序规则的补规则；评委判错的，写进评委的提示词当反例；误报多又没拦住过真错的规则，放宽或去掉。">
      <DataTable rowKey={row => `${row.check}/${row.announcement_id}/${row.field}`} rows={result.disagreements} empty="没有不一致的格（或者还没判）。" columns={[
        { key: "kind", title: "", width: "4rem", render: row => <Tag tone={row.kind === "漏放" ? "bad" : "warn"}>{row.kind}</Tag> },
        { key: "check_label", title: "哪种核查" },
        { key: "title", title: "公告 / 字段", render: row => <><Link href={`/events/${row.announcement_id}${row.page ? `?page=${row.page}&quote=${encodeURIComponent(row.quote || "")}` : ""}`}>{row.title}</Link><small>{row.label}：{row.value ?? "（空）"}</small></> },
        { key: "human", title: "你判的", render: row => <>{row.human}<small>{row.source}{row.human_note ? ` · ${row.human_note}` : ""}</small></> },
        { key: "reason", title: "核查怎么说", render: row => row.kind === "漏放" ? "放行了" : row.reason || "标了可疑" },
      ]} />
    </Card>
  </>;
}
