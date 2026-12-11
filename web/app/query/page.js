import { PageHeader } from "../../components/ui";
import { workbenchContext } from "../../lib/server";
import QueryPanel from "./QueryPanel";

export default async function Page() {
  const { role, asOf } = await workbenchContext();
  return <>
    <PageHeader title="智能问数" note="先审统计范围，再确认取数。打回时写明哪一项要改。" />
    <QueryPanel key={role + asOf} role={role} asOf={asOf} />
  </>;
}
