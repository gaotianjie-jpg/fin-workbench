import Link from "next/link";
import { Card, DataTable, ErrorNote, Field, PageHeader, Pagination, Tag } from "../../components/ui";
import { amountRange, formatYuan } from "../../lib/buyback";
import { formatDate, formatTime } from "../../lib/format";
import { readBackend, readBackendOr } from "../../lib/server";

const size = 30;
// 回购主题下多出按事件字段筛的几项；看全部主题或其他主题时只按目录筛。
const CATALOG = ["has_original", "security_code", "start", "end", "q"];
const EVENT = ["stage", "funding_source", "amount_min", "amount_max", "extracted", "industry"];

export default async function Events({ searchParams }) {
  const params = await searchParams;
  const number = Number(params.page);
  const page = Number.isSafeInteger(number) && number > 0 && number < 10000000 ? number : 1;
  const text = name => typeof params[name] === "string" ? params[name].trim() : "";
  const topic = ["all", "other"].includes(text("topic")) ? text("topic") : "share_buyback";
  const buyback = topic === "share_buyback";
  const names = buyback ? [...CATALOG, ...EVENT] : CATALOG;
  const filters = Object.fromEntries(names.map(name => [name, text(name)]));
  const query = new URLSearchParams({ limit: size, offset: (page - 1) * size });
  for (const [name, value] of Object.entries(filters)) if (value) query.set(name, value);
  if (!buyback) { query.set("count", "true"); if (topic === "other") query.set("topic", "other"); }
  const hrefFor = target => {
    const next = new URLSearchParams(Object.entries(filters).filter(([, value]) => value));
    if (!buyback) next.set("topic", topic);
    if (target > 1) next.set("page", target);
    const tail = next.toString();
    return tail ? `/events?${tail}` : "/events";
  };
  let result = null;
  let failure = "";
  try {
    result = await readBackend(`${buyback ? "/buyback/radar" : "/announcements"}?${query}`, { timeout: 12000 });
  } catch (error) {
    // 单独显示读取失败，避免把故障显示成空目录。
    failure = error.status === 422 ? "筛选条件填得不对，请检查日期和金额。" : "公告目录暂不可读，请检查后端和数据库。";
  }
  const facets = buyback ? await readBackendOr("/buyback/radar/facets", { events: 0, stages: [], funding_sources: [], industries: [] }) : null;
  const columns = [
    { key: "published_at", title: "挂网时间（上海）", width: "10rem", render: item => item.announcement_time_known === false
      ? <>{formatDate(item.published_at)}<small>挂网时刻未知</small></> : formatTime(item.published_at) },
    { key: "security", title: "证券", width: "8rem", render: item => <>{item.security_name}<small>{item.security_code}</small>
      {item.code_needs_review && <Tag tone="warn">代码待核实</Tag>}</> },
    { key: "title", title: "公告标题", render: item => <>
      <Link href={`/events/${encodeURIComponent(item.announcement_id)}`}>{item.title}</Link>
      <small><a href={item.official_url} target="_blank" rel="noreferrer">官方原件</a></small></> },
    ...(buyback ? [
      { key: "stage", title: "阶段", width: "7rem", render: item => item.event_id == null ? <span className="muted">还没抽</span> : item.stage || "—" },
      { key: "amount", title: "方案金额", width: "12rem", render: item => item.event_id == null ? "" : <>{amountRange(item.amount_lower, item.amount_upper)}
        {item.repurchased_amount != null && <small>已回购 {formatYuan(item.repurchased_amount)}</small>}</> },
      { key: "funding_source", title: "资金来源", width: "9rem", render: item => item.event_id == null ? "" : item.funding_source || "—" },
    ] : [{ key: "topic", title: "主题", width: "5rem", render: item => item.topic === "share_buyback" ? "回购" : "其他" }]),
    { key: "has_original", title: "原件", width: "5.5rem", render: item => item.has_original
      ? <Tag tone="good">有原件</Tag> : <Tag>未归档</Tag> },
  ];
  return <>
    <PageHeader title="事件雷达和原件核验" note={buyback
      ? `回购公告和已经抽出来的事件（现在库里有 ${facets.events} 份公告抽出了事件）。点标题进核验页：左边是字段和同一轮回购的各个版本，右边看原件。`
      : "公告目录。点标题进核验页。"}>
      <Link className="button small" href="/pit">更正前后回放</Link>
      <Link className="button small" href="/events/dictionary">字段字典</Link>
      <Link className="button small" href="/prompts/buyback_extract">提示词</Link>
      <Link className="button small primary" href="/events/spot-check">抽查 10 份</Link>
    </PageHeader>
    <Card>
      <form className="filters" action="/events" method="get">
        <Field label="主题"><select name="topic" defaultValue={topic}>
          <option value="share_buyback">回购</option><option value="all">全部</option><option value="other">其他</option></select></Field>
        {buyback && <>
          <Field label="阶段"><select name="stage" defaultValue={filters.stage}><option value="">全部</option>
            {facets.stages.map(item => <option key={item.value} value={item.value}>{item.value}（{item.count}）</option>)}</select></Field>
          <Field label="资金来源"><select name="funding_source" defaultValue={filters.funding_source}><option value="">全部</option>
            {facets.funding_sources.map(item => <option key={item.value} value={item.value}>{item.value}（{item.count}）</option>)}</select></Field>
          <Field label="金额上限从（万元）"><input type="number" min="0" step="any" name="amount_min" defaultValue={filters.amount_min} style={{ width: "7rem" }} /></Field>
          <Field label="到（万元）"><input type="number" min="0" step="any" name="amount_max" defaultValue={filters.amount_max} style={{ width: "7rem" }} /></Field>
          {facets.industries.length > 0 && <Field label="行业"><select name="industry" defaultValue={filters.industry}><option value="">全部</option>
            {facets.industries.map(name => <option key={name} value={name}>{name}</option>)}</select></Field>}
          <Field label="事件"><select name="extracted" defaultValue={filters.extracted}>
            <option value="">全部</option><option value="true">已抽出事件</option><option value="false">还没抽</option></select></Field>
        </>}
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
