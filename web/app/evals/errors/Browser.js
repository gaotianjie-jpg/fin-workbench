"use client";

import { useMemo, useState } from "react";
import { Card, DataTable, PdfPanel, Stat, StatGrid, Tag } from "../../../components/ui";
import { routeName } from "../_components/format";

const TONE = { fatal: "bad", serious: "warn", minor: "info", ignore: "neutral" };

// 错例分类：左边是"字段 × 哪种错"的排行，点一类看具体公告；点一条，右边翻到原件里的那句话。
export default function Browser({ data }) {
  const [open, setOpen] = useState(data.groups[0]?.key || null);
  const [picked, setPicked] = useState(null);
  const group = data.groups.find(item => item.key === open);
  // 模型给了出处就标它的；模型留空的标答案的出处。
  // 只给页码和原句（按文字找，能画出黄框）；带确切位置时有的原件映射不到 PDF 文字层。
  const target = useMemo(() => {
    const shown = picked && (picked.got_cell?.page ? picked.got_cell : picked.answer_cell?.page ? picked.answer_cell : null);
    return shown ? { page: shown.page, quote: shown.quote } : null;
  }, [picked]);
  const top = data.groups[0];

  return <>
    <StatGrid>
      <Stat label="错的格（条）" value={data.total} hint={`提示词 ${data.card.prompt_version} · ${routeName(data.card.route, data.card.thinking)} · 成绩单 #${data.card.id}`} />
      <Stat label="致命" value={data.levels.fatal} tone={data.levels.fatal ? "bad" : "good"} hint="有致命的先修致命的" />
      <Stat label="严重" value={data.levels.serious} />
      <Stat label="一般" value={data.levels.minor} />
      <Stat label="最常见的一类" value={top ? `${top.label} · ${top.kind_label}` : "—"} hint={top ? `${top.count} 条，占 ${(100 * top.count / data.total).toFixed(0)}%` : ""} />
    </StatGrid>
    <Card title="按大类看" note="同一格可以既值错又原句对不上，各算一条。">
      <div className="row-gap">{data.types.map(item => <Tag key={item.type}>{item.type} {item.count}</Tag>)}</div>
    </Card>
    <div className="split">
      <div className="split-left">
        <Card title="字段 × 哪种错，从多到少" note="点一行，下面列出这一类的每一条。">
          <DataTable rowKey="key" rows={data.groups} activeKey={open} empty="这张成绩单没有错格。"
            onRowClick={row => { setOpen(row.key); setPicked(null); }} columns={[
              { key: "label", title: "字段" },
              { key: "kind_label", title: "哪种错", render: row => <>{row.kind_label}<small>{row.type}</small></> },
              { key: "level", title: "级别", render: row => <Tag tone={TONE[row.level]}>{row.level_label}</Tag> },
              { key: "count", title: "条数", align: "right", render: row => <strong>{row.count}</strong> },
              { key: "where", title: "金标 / 银标", align: "right", render: row => `${row.gold} / ${row.silver}` },
            ]} />
        </Card>
        {group && <Card title={`${group.label} · ${group.kind_label}（${group.count} 条）`} note={`${group.explain}。点一条，右边翻到原件。`}>
          <DataTable rowKey={row => `${row.set}/${row.announcement_id}`} rows={group.cases} activeKey={picked && `${picked.set}/${picked.announcement_id}`}
            onRowClick={row => setPicked(row)} columns={[
              { key: "title", title: "公告", render: row => <>{row.security_name} <Tag tone={row.set === "金标" ? "info" : "neutral"}>{row.set}</Tag><small>{row.title}</small></> },
              { key: "got", title: "模型抽的", render: row => <>{row.got ?? "（空）"}{row.got_cell?.quote && <small>第 {row.got_cell.page ?? "?"} 页：{row.got_cell.quote}</small>}
                {row.got_cell?.verified === false && <small className="bad">核对没过：{row.got_cell.reason}</small>}</> },
              { key: "answer", title: "答案", render: row => <>{row.answer ?? "（空）"}{row.answer_cell?.quote && <small>第 {row.answer_cell.page ?? "?"} 页：{row.answer_cell.quote}</small>}</> },
            ]} />
        </Card>}
      </div>
      <div className="split-right">
        {picked ? <PdfPanel announcementId={picked.announcement_id} target={target} />
          : <div className="empty">点左边的一条错例，这里显示它的原件，并翻到模型给的那句话。</div>}
      </div>
    </div>
  </>;
}
