import Link from "next/link";
import { EmptyState, ErrorNote, PageHeader } from "../../../components/ui";
import { formatTime } from "../../../lib/format";
import { readBackend } from "../../../lib/server";
import { routeName } from "../_components/format";
import Browser from "./Browser";

export default async function Page({ searchParams }) {
  const { card } = await searchParams;
  let data, cards;
  try {
    [data, cards] = await Promise.all([
      readBackend(`/evals/errors${card ? `?card_id=${encodeURIComponent(card)}` : ""}`, { timeout: 15000 }),
      readBackend("/evals/scorecards?limit=12", { timeout: 8000 }),
    ]);
  } catch (error) {
    return <><PageHeader title="错例分类" /><ErrorNote>{error.message}</ErrorNote></>;
  }
  const header = <PageHeader title="错例分类"
    note="调优的第二、三步：把一次评测里所有错的格连同原件一条条看，按原因归类，数每类多少条。先修致命的，没有致命的就修最常见的一类，一次只改一处。" />;
  if (!data.card) return <>{header}<EmptyState>还没有成绩单。先到“成绩单”页测一次基线。</EmptyState></>;
  return <>
    {header}
    <nav className="row-gap" aria-label="看哪一张成绩单" style={{ marginBottom: "1rem" }}>
      <span className="muted">看哪一次评测：</span>
      {cards.items.map(item => <Link key={item.id} className={`button small ${item.id === data.card.id ? "primary" : ""}`} href={`/evals/errors?card=${item.id}`}>
        #{item.id} {item.prompt_version} / {routeName(item.route, item.thinking)} · {formatTime(item.created_at)}</Link>)}
    </nav>
    <Browser key={data.card.id} data={data} />
  </>;
}
