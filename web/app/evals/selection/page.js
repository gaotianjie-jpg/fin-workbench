import { ErrorNote, PageHeader } from "../../../components/ui";
import { readBackend } from "../../../lib/server";
import Panel from "./Panel";

export default async function Page() {
  let options, initial;
  try {
    [options, initial] = await Promise.all([readBackend("/evals/options"), readBackend("/evals/selection", { timeout: 8000 })]);
  } catch (error) {
    return <><PageHeader title="选型对比" /><ErrorNote>{error.message}</ErrorNote></>;
  }
  return <>
    <PageHeader title="选型对比" note="选模型只认自己考题上的成绩：效果、成本、延迟、稳定性四样一起比。榜单和厂商自报的分数只能用来圈候选，不能用来定主力。" />
    <Panel options={options} initial={initial} />
  </>;
}
