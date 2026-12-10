import Link from "next/link";
import { Card, ErrorNote, PageHeader, PromptEditor } from "../../../components/ui";

const NAMES = { buyback_extract: "回购抽取", kb_qa: "知识问答", investigator: "小侦探" };

export default async function Prompts({ params }) {
  const { name } = await params;
  if (!/^[a-z][a-z0-9_]*$/.test(name)) {
    return <><PageHeader title="提示词" /><ErrorNote>提示词名称只能用小写字母、数字和下划线。</ErrorNote></>;
  }
  return <>
    <PageHeader title={`提示词 · ${NAMES[name] || name}`} note="左边写，右边看历史版本和差异。保存不会覆盖旧版本，每次存成一个新版本。">
      <Link className="button small ghost" href="/events?has_original=true&topic=share_buyback">去挑一份公告试抽</Link>
    </PageHeader>
    <Card><PromptEditor name={name} /></Card>
  </>;
}
