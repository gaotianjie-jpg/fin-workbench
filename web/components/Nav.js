"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

// 导航项来自 web/config/nav/*.json，由 layout 读好传进来。
export default function Nav({ items }) {
  const here = usePathname();
  const current = items.filter(item => item.href === "/" ? here === "/" : here === item.href || here.startsWith(item.href + "/"))
    .sort((a, b) => b.href.length - a.href.length)[0]?.href;
  return <nav aria-label="工作台页面">{items.map(item =>
    <Link href={item.href} key={item.href} aria-current={item.href === current ? "page" : undefined}>{item.label}</Link>
  )}</nav>;
}
