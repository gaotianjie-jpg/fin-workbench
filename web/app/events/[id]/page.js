import Link from "next/link";
import { Card, ErrorNote, PageHeader, Tag } from "../../../components/ui";
import { formatTime } from "../../../lib/format";
import { readBackend, readBackendOr } from "../../../lib/server";
import { parsePage } from "../../../lib/pdfpage";
import Workbench from "./Workbench";

// 可以带着出处直接打开：/events/<公告编号>?page=2&quote=原句，右边的原件会翻到那页并标出原句。
export default async function Event({ params, searchParams }) {
  const { id } = await params;
  const query = await searchParams;
  const page = parsePage(query.page, Number.MAX_SAFE_INTEGER);
  const initialTarget = page != null
    ? { page, quote: typeof query.quote === "string" ? query.quote : "" } : null;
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
  const [prompts, dictionaries, history] = await Promise.all([
    readBackendOr("/prompts/buyback_extract", { versions: [] }),
    readBackendOr("/buyback/dictionaries", { versions: [], bindings: {} }),
    readBackendOr(`/buyback/announcements/${encodeURIComponent(id)}/events`, { events: [], round: [] }),
  ]);
  return <>
    <PageHeader title={item.title} note={`${item.security_name} ${item.security_code} · 挂网 ${formatTime(item.published_at)} · 可用 ${formatTime(item.available_at)}`}>
      {item.archived ? <Tag tone="good">有原件</Tag> : <Tag>未归档</Tag>}
      <a className="button small" href={item.official_url} target="_blank" rel="noreferrer">官方原件</a>
      <Link className="button small ghost" href="/events">返回目录</Link>
    </PageHeader>
    {item.archived
      ? <Workbench announcementId={item.announcement_id} canExtract={item.topic === "share_buyback" && !item.code_needs_review}
          versions={prompts.versions} initialTarget={initialTarget} dictionaries={dictionaries.versions}
          bindings={dictionaries.bindings} events={history.events} round={history.round} />
      : <Card><p>这份公告的原件还没有归档到外置盘，暂时不能抽取和核验。可以先点右上角看官方原件。</p></Card>}
  </>;
}
