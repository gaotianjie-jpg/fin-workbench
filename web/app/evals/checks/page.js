import { ErrorNote, PageHeader } from "../../../components/ui";
import { readBackend } from "../../../lib/server";
import Panel from "./Panel";

export default async function Page() {
  let options, initial;
  try {
    [options, initial] = await Promise.all([readBackend("/evals/options"), readBackend("/evals/checks", { timeout: 8000 })]);
  } catch (error) {
    return <><PageHeader title="四种自动核查" /><ErrorNote>{error.message}</ErrorNote></>;
  }
  const reword = `由 ${initial.reword_route} 改写措辞`;
  return <>
    <PageHeader title="四种自动核查" note="不需要标准答案的打分办法：程序规则管格式和自洽，跑两遍管模型自己没把握，评委管意思对不对，换个说法管是不是碰巧对。" />
    <Panel options={{ ...options, reword_note: reword }} initial={initial} />
  </>;
}
