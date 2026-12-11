import { ErrorNote, PageHeader } from "../../components/ui";
import { readBackend, workbenchContext } from "../../lib/server";
import Cases from "./Cases";
import PitTools from "./PitTools";

export default async function Page({ searchParams }) {
  const params = await searchParams;
  const id = typeof params.case === "string" ? params.case : "";
  const casesPath = id ? "/pit/cases?" + new URLSearchParams({ selected_id: id }) : "/pit/cases";
  const [{ asOf }, cases, rules] = await Promise.all([
    workbenchContext(),
    readBackend(casesPath).then(data => ({ data }), error => ({ error: error.message })),
    readBackend("/pit/rules").then(data => ({ data }), error => ({ error: error.message })),
  ]);
  return <>
    <PageHeader title="时点回放" note="拨动顶部日期，查看当日收盘时已经可用的回购公告和修订。" />
    {cases.error && <ErrorNote>{cases.error}</ErrorNote>}
    <Cases items={cases.data?.items || []} selectedId={id} asOf={asOf} />
    {rules.error && <ErrorNote>{rules.error}</ErrorNote>}
    <PitTools asOf={asOf} rules={rules.data} />
  </>;
}
