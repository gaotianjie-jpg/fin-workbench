import Link from "next/link";
import { Card, DataTable, EmptyState, ErrorNote, PageHeader, PdfPanel } from "../../components/ui";
import { readBackend, workbenchContext } from "../../lib/server";
import Choice from "./Choice";
import styles from "./parsing.module.css";

const names = { pdfplumber: "pdfplumber", docling: "Docling" };
const fmt = (v, digits) => v == null ? "未测齐" : Number(v).toFixed(digits);

function Grid({ engine, part }) {
  const result = part[engine];
  if (!result) return <article><h3>{names[engine]}</h3><EmptyState>尚未完成这份原件的解析</EmptyState></article>;
  return <article className={styles.tool}>
    <h3>{names[engine]}</h3>
    <p>正确 {result.correct} / {result.cells} 格，额外 {result.extra} 格</p>
    <p>单位说明 {result.unit || "未读到"}</p>
    {result.header_rows?.length ? <div className="scroll"><table className="data-table" aria-label="识别的表头">
      <caption>识别的表头</caption><tbody>{result.header_rows.map((row, i) =>
        <tr key={i}>{row.map((text, j) => <td key={j}>{text ?? "↳"}</td>)}</tr>)}</tbody>
    </table></div> : <p>表头未识别</p>}
    {result.continued_from && <p>承接第 {result.continued_from.page} 页第 {result.continued_from.table} 张表</p>}
    {result.source_pages.length > 1 && <p>解析器合并了第 {result.source_pages.join("、")} 页</p>}
    <div className="scroll"><table className="data-table"><tbody>
      {result.grid.map((row, r) => <tr key={r}>{row.map((c, i) =>
        <td key={i} className={c.match ? "" : styles.different}>
          {c.missing ? "漏读" : c.text === null ? "↳" : c.text || "（空）"}
          {!c.match && <small>参考：{c.expected === null ? "没有独立格" : c.expected || "（空）"}</small>}
        </td>)}</tr>)}
    </tbody></table></div>
  </article>;
}

export default async function Parsing({ searchParams }) {
  const query = await searchParams;
  const ann = typeof query.announcement_id === "string" ? query.announcement_id : "";
  let data;
  try {
    data = await readBackend("/parsing" + (ann ? "?announcement_id=" + encodeURIComponent(ann) : ""));
  } catch (err) { return <><PageHeader title="解析器对比" /><ErrorNote>{err.message}</ErrorNote></>; }
  const context = await workbenchContext();
  const part = data.details.find(p => p.page === Number(query.page) && p.table === Number(query.table))
    || data.details[0];
  const metrics = Object.values(data.metrics);
  return <>
    <PageHeader title="原件核验 · 解析器对比">
      <a className="button" href="/api/parsing/report" download>导出解析工具选型意见</a>
    </PageHeader>
    <Card title="同一批人工参考答案" note={`${data.samples.length} 份原件、${data.tables} 个逐页表格。准确率用正确格除以参考格，额外格另列。耗时按全部解析页数加权，模型预先载入。`}>
      <DataTable rows={metrics} rowKey="engine" columns={[
        { key: "engine", title: "工具", render: m => names[m.engine] },
        { key: "documents", title: "已解析原件", render: m => `${m.documents} / ${m.required}` },
        { key: "correct", title: "正确格 / 参考格", render: m => `${m.correct} / ${m.cells}` },
        { key: "accuracy", title: "准确率", render: m => m.accuracy == null ? "未测齐" : fmt(m.accuracy, 2) + "%" },
        { key: "extra", title: "额外格" }, { key: "pages", title: "总页数" },
        { key: "seconds_per_page", title: "秒/页", render: m => fmt(m.seconds_per_page, 3) }
      ]}/>
    </Card>
    <Card title="选择公告">
      {data.samples.length ? <ul>{data.samples.map(s => <li key={s.announcement_id}>
        <Link href={`/parsing?announcement_id=${encodeURIComponent(s.announcement_id)}`}
          aria-current={ann === s.announcement_id ? "true" : undefined}>{s.security_code} · {s.title}</Link>
      </li>)}</ul> : <EmptyState>当前时点还没有已装载的参考答案</EmptyState>}
    </Card>
    {ann && !part && <EmptyState>这份公告在当前时点没有已装载的表格参考答案</EmptyState>}
    {part && <Card title="逐格核验" note="标红处与人工参考答案不同。↳ 表示合并覆盖的位置。">
      <div className={styles.links}>{data.details.map(t =>
        <Link className="button small" key={`${t.page}-${t.table}`} aria-current={t === part ? "true" : undefined}
          href={`/parsing?announcement_id=${encodeURIComponent(ann)}&page=${t.page}&table=${t.table}`}>
          第 {t.page} 页 · 表 {t.table} {t.label}</Link>)}</div>
      {part.unit && <p>原件标注的单位：{part.unit}</p>}
      <div className={styles.comparison}><div><PdfPanel announcementId={ann} target={{ page: part.page }} /></div>
        <div className={styles.outputs}>
          {Object.keys(names).map(engine => <Grid key={engine} engine={engine} part={part} />)}
        </div></div>
    </Card>}
    <Card title="许可与默认工具"><DataTable rows={data.licenses} rowKey={r => r[0]} columns={[
      {key: "name", title: "工具", render: r => r[0]}, {key: "terms", title: "使用条件", render: r => r[1]}
    ]}/><Choice current={data.choice} replaying={!!context.asOf}/></Card>
  </>;
}
