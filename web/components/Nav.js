"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

const pages = [
  ["/", "首页"], ["/events", "事件雷达和原件核验"], ["/query", "智能问数"],
  ["/knowledge", "知识问答"], ["/investigator", "小侦探工作间"], ["/ledger", "账本、评测和运维"],
];

export default function Nav() {
  const here = usePathname();
  return <nav aria-label="工作台页面">{pages.map(([url, name]) =>
    <Link href={url} key={url} aria-current={url === here ? "page" : undefined}>{name}</Link>
  )}</nav>;
}
