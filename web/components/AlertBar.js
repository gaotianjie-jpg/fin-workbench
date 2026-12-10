"use client";

import { useState } from "react";
import { api } from "../lib/client";

const LEVELS = { info: "提示", warning: "警告", critical: "严重" };
const time = new Intl.DateTimeFormat("zh-CN", { timeZone: "Asia/Shanghai", dateStyle: "short", timeStyle: "short", hour12: false });

// 顶栏下面的红条：有未确认告警时出现，点开看详情，可逐条确认。
export default function AlertBar({ alerts }) {
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState(alerts);
  const [error, setError] = useState("");
  if (items.length === 0) return null;

  async function ack(id) {
    setError("");
    try {
      await api(`/alerts/${id}/ack`, { method: "POST", body: {} });
      setItems(items.filter(item => item.id !== id));
    } catch (failure) {
      setError(failure.message);
    }
  }

  return <div className="alert-bar" role="alert">
    <button type="button" className="alert-summary" aria-expanded={open} onClick={() => setOpen(!open)}>
      <strong>{items.length} 条未确认告警</strong>
      <span>{items[0].title}</span>
      <span className="alert-toggle">{open ? "收起" : "查看"}</span>
    </button>
    {open && <ul className="alert-list">{items.map(item => <li key={item.id}>
      <div>
        <span className={`tag tag-${item.level === "info" ? "info" : item.level === "warning" ? "warn" : "bad"}`}>{LEVELS[item.level] || item.level}</span>
        <b>{item.title}</b>
        <small>{item.source} · {time.format(new Date(item.created_at))}</small>
        {item.detail && <p>{item.detail}</p>}
      </div>
      <button type="button" className="button small" onClick={() => ack(item.id)}>确认</button>
    </li>)}
    {error && <li className="bad">{error}</li>}</ul>}
  </div>;
}
