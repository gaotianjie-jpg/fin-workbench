// 不带交互的界面小件，服务端组件和客户端组件都能用。样式在 app/style.css 的"公共组件"一节。
import Link from "next/link";

// 页头：标题、一句说明，右侧放操作按钮。
export function PageHeader({ title, note, children }) {
  return <header className="page-header">
    <div><h1>{title}</h1>{note && <p className="page-note">{note}</p>}</div>
    {children && <div className="page-actions">{children}</div>}
  </header>;
}

// 卡片：一块有标题的内容区。
export function Card({ title, note, actions, children, className = "" }) {
  return <section className={`card ${className}`}>
    {(title || actions) && <div className="card-head">
      <div>{title && <h2>{title}</h2>}{note && <p className="card-note">{note}</p>}</div>
      {actions && <div className="card-actions">{actions}</div>}
    </div>}
    {children}
  </section>;
}

// 指标数字块：一个数、它的单位、下面一行小字。tone 取 good、bad、warn 时数字变色。
export function Stat({ label, value, unit, hint, tone }) {
  return <div className="stat">
    <div className="stat-label">{label}</div>
    <div className={`stat-value ${tone || ""}`}>{value ?? "—"}{unit && <span className="stat-unit">{unit}</span>}</div>
    {hint && <div className="stat-hint">{hint}</div>}
  </div>;
}

export function StatGrid({ children }) {
  return <div className="stat-grid">{children}</div>;
}

// 数据表。columns: [{ key, title, render?(row), align?: "right", width? }]；rows 为空时显示 empty。
export function DataTable({ columns, rows, rowKey = "id", empty = "暂无数据", onRowClick, activeKey }) {
  if (!rows || rows.length === 0) return <EmptyState>{empty}</EmptyState>;
  const keyOf = typeof rowKey === "function" ? rowKey : row => row[rowKey];
  return <div className="scroll"><table className="data-table">
    <thead><tr>{columns.map(column =>
      <th key={column.key} className={column.align === "right" ? "num" : undefined}
        style={column.width ? { width: column.width } : undefined}>{column.title}</th>)}</tr></thead>
    <tbody>{rows.map(row => {
      const key = keyOf(row);
      return <tr key={key} onClick={onRowClick ? () => onRowClick(row) : undefined}
        className={[onRowClick ? "clickable" : "", activeKey === key ? "active" : ""].join(" ").trim() || undefined}>
        {columns.map(column => <td key={column.key} className={column.align === "right" ? "num" : undefined}>
          {column.render ? column.render(row) : row[column.key] ?? "—"}</td>)}
      </tr>;
    })}</tbody>
  </table></div>;
}

// 标签。tone: neutral（缺省）、good、bad、warn、info。
export function Tag({ tone = "neutral", children }) {
  return <span className={`tag tag-${tone}`}>{children}</span>;
}

// 翻页。hrefFor(page) 给出某一页的地址；不知道总页数时只给 hasMore。
export function Pagination({ page, hasMore, total, pageSize, hrefFor }) {
  const pages = total != null && pageSize ? Math.max(1, Math.ceil(total / pageSize)) : null;
  return <nav className="pager" aria-label="翻页">
    {page > 1 ? <Link className="button" href={hrefFor(page - 1)}>上一页</Link> : <span className="button disabled">上一页</span>}
    <span className="pager-info">第 {page} 页{pages ? ` / 共 ${pages} 页` : ""}{total != null ? `，${total.toLocaleString("zh-CN")} 条` : ""}</span>
    {(pages ? page < pages : hasMore) ? <Link className="button" href={hrefFor(page + 1)}>下一页</Link> : <span className="button disabled">下一页</span>}
  </nav>;
}

// 按钮。variant: primary、default、danger、ghost。给了 href 就渲染成链接。
export function Button({ variant = "default", href, small, className = "", children, ...rest }) {
  const classes = `button ${variant === "default" ? "" : variant} ${small ? "small" : ""} ${className}`.replace(/\s+/g, " ").trim();
  if (href) return <Link className={classes} href={href} {...rest}>{children}</Link>;
  return <button type="button" className={classes} {...rest}>{children}</button>;
}

// 表单项：标签在上、控件在下，可带一行说明。
export function Field({ label, hint, children, wide }) {
  return <label className={`field ${wide ? "wide" : ""}`}>
    <span className="field-label">{label}</span>
    {children}
    {hint && <span className="field-hint">{hint}</span>}
  </label>;
}

export function EmptyState({ children = "暂无数据" }) {
  return <div className="empty">{children}</div>;
}

// 出错提示。把后端给的中文原因放进去。
export function ErrorNote({ children }) {
  return <div className="error-note" role="alert">{children}</div>;
}

export function Loading({ children = "加载中…" }) {
  return <div className="loading" role="status"><span className="spinner" aria-hidden="true" />{children}</div>;
}
