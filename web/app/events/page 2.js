import Link from "next/link";
import { Card, DataTable, ErrorNote, Field, PageHeader, Pagination, Tag } from "../../components/ui";
import { formatDate, formatTime } from "../../lib/format";
import { readBackend } from "../../lib/server";

const size = 30;
const FILTERS = ["topic", "has_original", "security_code", "start", "end", "q"];

export default async function Events({ searchParams }) {
  const params = await searchParams;
  const number = Number(params.page);
  const page = Number.isSafeInteger(number) && number > 0 && number < 10000000 ? number : 1;
  const filters = Object.fromEntries(FILTERS.map(name => [name, typeof params[name] === "string" ? params[name].trim() : ""]));
  const query = new URLSearchParams({ limit: size, offset: (page - 1) * size, count: "true" });
  for (const [name, value] of Object.entries(filters)) if (value) query.set(name, value);
  const hrefFor = target => {
    const next = new URLSearchParams(Object.entries(filters).filter(([, value]) => value));
    if (target > 1) next.set("page", target);
    const text = next.toString();
    return text ? `/events?${text}` : "/events";
  };
  let result = null;
  let failure = "";
  try {
    result = await readBackend(`/announcements?${query}`, { timeout: 8000 });
  } catch (error) {
    // 单独显示读取失败，避免把故障显示成空目录。
    failure = error.status === 422 ? "筛选条件填得不对，请检查日期。" : "公告目录暂不可读，请检查后端和数据库。";
  }
  const columns = [
    { key: "published_at", title: "挂网时间（上海）", width: "11rem", render: item => item.announcement_time_known === false
      ? <>{formatDate(item.published_at)}<small>挂网时刻未知</small></> : formatTime(item.published_at) },
    { key: "security", title: "证券", width: "9rem", render: item => <>{item.security_name}<small>{item.security_code}</small>
      {item.code_needs_review && <Tag tone="warn">代码待核实</Tag>}</> },
    { key: "title", title: "公告标题", render: item => <>
      <Link href={`/events/${encodeURIComponent(item.announcement_id)}`}>{item.title}</Link>
      <small><a href={item.official_url} target="_blank" rel="noreferrer">官方原件</a></small></> },
    { key: "topic", title: "主题", width: "5rem", render: item => item.topic === "share_buyback" ? "回购" : "其他" },
    { key: "has_original", title: "原件", width: "6rem", render: item => item.has_original
      ? <Tag tone="good">有原件</Tag> : <Tag>未归档</Tag> },
  ];
  return <>
    <PageHeader title="事件雷达和原件核验" note="公告目录。点标题进核验页：左边抽字段，右边看原件。" />
    <Card>
      <form className="filters" action="/events" method="get">
        <Field label="主题"><select name="topic" defaultValue={filters.topic}>
          <option value="">全部</option><option value="share_buyback">回购</option><option value="other">其他</option></select></Field>
        <Field label="原件"><select name="has_original" defaultValue={filters.has_original}>
          <option value="">全部</option><option value="true">已有原件</option><option value="false">未归档</option></select></Field>
        <Field label="证券代码"><input name="security_code" defaultValue={filters.security_code} placeholder="如 000001" size={10} /></Field>
        <Field label="挂网日期起"><input type="date" name="start" defaultValue={filters.start} /></Field>
        <Field label="挂网日期止"><input type="date" name="end" defaultValue={filters.end} /></Field>
        <Field label="标题关键词"><input name="q" defaultValue={filters.q} placeholder="如 方案" /></Field>
        <div className="filter-actions"><button type="submit" className="button primary">筛选</button>
          <Link className="button ghost" href="/events">清空</Link></div>
      </form>
    </Card>
    {failure ? <ErrorNote>{failure}</ErrorNote> : <>
      <DataTable columns={columns} rows={result.items} rowKey="announcement_id" empty="没有符合条件的公告。" />
      <Pagination page={page} hasMore={result.has_more === true} total={result.total} pageSize={size} hrefFor={hrefFor} />
    </>}
  </>;
}
