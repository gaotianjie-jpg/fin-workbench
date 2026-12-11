import Tabs from "./_components/Tabs";
import "./evals.css";

export const dynamic = "force-dynamic";

// 评测实验室：第 3 到 6 课的页面都在这下面，上面一排页签按课次排。
export default function Layout({ children }) {
  return <>
    <Tabs />
    {children}
  </>;
}
