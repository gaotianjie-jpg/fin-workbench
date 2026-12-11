import Link from "next/link";
import { Card, ErrorNote, PageHeader, Tag } from "../../../components/ui";
import { evidenceTarget, FIELDS } from "../../../lib/buyback";
import { formatTime } from "../../../lib/format";
import { readBackend, readBackendOr } from "../../../lib/server";
import { parsePage } from "../../../lib/pdfpage";
import Workbench from "./Workbench";

// 可以带着出处直接打开：/events/<公告编号>?page=2&quote=原句，右边的原件会翻到那页并标出原句。
export default async function Event({ params, searchParams }) {
  const { id } = await params;
  const query = await searchParams;
  const page = parsePage(query.page, Number.MAX_SAFE_INTEGER);
  let item;
  try {
    item = await readBackend(`/announcements/${encodeURIComponent(id)}`);
  } catch (error) {
    return <>
      <PageHeader title="原件核验" />
      <ErrorNote>{error.status === 404 ? error.message : "这份公告暂不可读，请检查后端和数据库。"}</ErrorNote>
      <p><Link href="/events">返回公告目录</Link></p>
    </>;
  }
  const linkedField = FIELDS.find(([name]) => name === query.field)?.[0];
  const versionQuery = linkedField && typeof query.event === "string" && /^[0-9]+$/.test(query.event)
    ? "?event_id=" + query.event : "";
  const [prompts, dictionaries, history] = await Promise.all([
    readBackendOr("/prompts/buyback_extract", { versions: [] }),
    readBackendOr("/buyback/dictionaries", { versions: [], bindings: {} }),
    readBackendOr(`/buyback/announcements/${encodeURIComponent(id)}/events${versionQuery}`, { events: [], round: [] }),
  ]);
  // 按该回放时点可见的事件和字段取原始证据，同一公告的不同抽取版本各用自己的位置。
  const linkedEvent = linkedField && history.events.find(event => String(event.id) === query.event);
  const initialTarget = evidenceTarget(linkedEvent?.evidence?.[linkedField]) ?? (page != null
    ? { page, quote: typeof query.quote === "string" ? query.quote : "" } : null);
  return <>
    <PageHeader title={item.title} note={`${item.security_name} ${item.security_code} · 挂网 ${formatTime(item.published_at)} · 可用 ${formatTime(item.available_at)}`}>
      {item.archived ? <Tag tone="good">有原件</Tag> : <Tag>未归档</Tag>}
      <a className="button small" href={item.official_url} target="_blank" rel="noreferrer">官方原件</a>
      {item.archived && <Link className="button small" href={`/parsing?announcement_id=${encodeURIComponent(id)}`}>对比解析工具</Link>}
      <Link className="button small ghost" href="/events">返回目录</Link>
    </PageHeader>
    {item.archived
      ? <Workbench key={JSON.stringify([id, query.event, query.field, page, query.quote])}
          announcementId={item.announcement_id} canExtract={item.topic === "share_buyback" && !item.code_needs_review}
          versions={prompts.versions} initialTarget={initialTarget} dictionaries={dictionaries.versions}
          bindings={dictionaries.bindings} keptEvent={linkedEvent || history.events[0]}
          initialField={linkedEvent ? linkedField : null} round={history.round} />
      : <Card><p>这份公告的原件还没有归档到外置盘，暂时不能抽取和核验。可以先点右上角看官方原件。</p></Card>}
  </>;
}
