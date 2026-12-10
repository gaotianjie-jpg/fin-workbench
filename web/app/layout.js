import AlertBar from "../components/AlertBar";
import LessonCard from "../components/LessonCard";
import Nav from "../components/Nav";
import Toolbar from "../components/Toolbar";
import { lessonList } from "../lib/lessons";
import { navItems } from "../lib/nav";
import { readBackend, readBackendOr, workbenchContext } from "../lib/server";
import "./style.css";

export const dynamic = "force-dynamic";
export const metadata = { title: "A 股事件投研工作台", description: "公告目录与回购事件核验" };

export default async function Layout({ children }) {
  let spend = "暂不可读";
  const [context, items, lessons, alerts] = await Promise.all([
    workbenchContext(), navItems(), lessonList(),
    readBackendOr("/alerts?active=1&limit=20", { items: [] }, { timeout: 2500 }),
  ]);
  try {
    const value = await readBackend("/spend/today");
    if (value.currency === "USD" && value.amount != null && Number.isFinite(Number(value.amount))) {
      spend = new Intl.NumberFormat("zh-CN", {
        style: "currency", currency: "USD", minimumFractionDigits: 2, maximumFractionDigits: 6,
      }).format(Number(value.amount));
    }
  } catch {
    // 费用来源暂不可用时保留缺失状态。
  }
  return <html lang="zh-CN"><body>
    <div className="topbar">
      <Toolbar spend={spend} version={process.env.APP_VERSION || "v0.1.0"} role={context.role} asOf={context.asOf} />
      <AlertBar alerts={Array.isArray(alerts.items) ? alerts.items : []} />
    </div>
    <div className="shell"><Nav items={items} /><main>{children}</main><LessonCard lessons={lessons} /></div>
  </body></html>;
}
