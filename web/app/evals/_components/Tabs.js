"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

const TABS = [
  { href: "/evals", label: "总览" },
  { lesson: "第 3 课" },
  { href: "/evals/gold", label: "金标核定" },
  { href: "/evals/silver", label: "银标和抽检" },
  { href: "/evals/baseline", label: "成绩单" },
  { lesson: "第 4 课" },
  { href: "/evals/checks", label: "四种自动核查" },
  { href: "/evals/severity", label: "错误分级清单" },
  { href: "/evals/reconcile", label: "对表" },
  { href: "/evals/pool", label: "待审池" },
  { lesson: "第 5 课" },
  { href: "/evals/errors", label: "错例分类" },
  { href: "/evals/compare", label: "前后对比" },
  { lesson: "第 6 课" },
  { href: "/evals/selection", label: "选型对比" },
];

export default function Tabs() {
  const here = usePathname();
  const current = TABS.filter(tab => tab.href && (here === tab.href || here.startsWith(tab.href + "/")))
    .sort((a, b) => b.href.length - a.href.length)[0]?.href;
  return <nav className="eval-tabs" aria-label="评测实验室的页面">
    {TABS.map(tab => tab.lesson
      ? <span className="lesson" key={tab.lesson}>{tab.lesson}</span>
      : <Link key={tab.href} href={tab.href} aria-current={tab.href === current ? "page" : undefined}>{tab.label}</Link>)}
  </nav>;
}
