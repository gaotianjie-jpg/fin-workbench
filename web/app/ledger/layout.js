import SubTabs from "../../components/SubTabs";
import { tabItems } from "../../lib/tabs";

// "账本、评测和运维"下面的标签条。要加标签就在 web/config/ledger-tabs/ 放一个 JSON 文件。
export default async function LedgerLayout({ children }) {
  const items = [{ href: "/ledger", label: "总览", order: 0 }, ...await tabItems("ledger-tabs")];
  return <><SubTabs items={items} root="/ledger" />{children}</>;
}
