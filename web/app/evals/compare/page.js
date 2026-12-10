import { ErrorNote, PageHeader } from "../../../components/ui";
import { readBackend } from "../../../lib/server";
import Panel from "./Panel";

export default async function Page() {
  let options;
  try {
    options = await readBackend("/evals/options");
  } catch (error) {
    return <><PageHeader title="前后对比" /><ErrorNote>{error.message}</ErrorNote></>;
  }
  return <>
    <PageHeader title="前后对比" note="全量回归：改之前和改之后在同一套考题上各跑一遍。看四样——金标和银标 F1、致命错误条数、单份费用和耗时、各种错的条数。" />
    <Panel options={options} />
  </>;
}
