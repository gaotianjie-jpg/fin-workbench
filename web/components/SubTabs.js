"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

// 页内标签条。root 是这一组的首页地址，只在完全相等时算选中；其余按前缀。
export default function SubTabs({ items, root }) {
  const here = usePathname();
  return <nav className="subtabs" aria-label="页内标签">{items.map(item => {
    const active = item.href === root ? here === root : here === item.href || here.startsWith(item.href + "/");
    return <Link key={item.href} href={item.href} aria-current={active ? "page" : undefined}>{item.label}</Link>;
  })}</nav>;
}
