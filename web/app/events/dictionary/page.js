import Link from "next/link";
import { ErrorNote, PageHeader } from "../../../components/ui";
import { readBackend } from "../../../lib/server";
import DictionaryEditor from "./DictionaryEditor";

export default async function Page() {
  let data;
  try {
    data = await readBackend("/buyback/dictionaries");
  } catch (error) {
    return <><PageHeader title="字段字典" /><ErrorNote>{error.message}</ErrorNote></>;
  }
  return <>
    <PageHeader title="回购字段字典" note="这张表每一格填什么。阶段、用途、资金来源三格只能从你定的选项里选；金额和日期只抄原文。保存不覆盖旧版本，每次存成一个新版本。">
      <Link className="button small ghost" href="/prompts/buyback_extract">下一步：写提示词</Link>
      <Link className="button small ghost" href="/events">返回事件雷达</Link>
    </PageHeader>
    <DictionaryEditor initial={data} />
  </>;
}
