import Link from "next/link";
import { PageHeader } from "../../../components/ui";
import { readBackendOr } from "../../../lib/server";
import SpotCheck from "./SpotCheck";

// 带 batch=<组号> 打开，就接着看那一次抽查。
export default async function Page({ searchParams }) {
  const query = await searchParams;
  const [prompts, dictionaries, recent] = await Promise.all([
    readBackendOr("/prompts/buyback_extract", { versions: [] }),
    readBackendOr("/buyback/dictionaries", { versions: [], bindings: {} }),
    readBackendOr("/lab/batches?kind=spot&limit=8", { items: [] }),
  ]);
  return <>
    <PageHeader title="抽查 10 份" note="随机抽 10 份有原件的回购公告，用你的提示词逐份抽取；你对照右边的原件，逐格点“对”或“错”。空着的格也要判：原文确实没写，空着才算对。">
      <Link className="button small ghost" href="/events">返回事件雷达</Link>
    </PageHeader>
    <SpotCheck versions={prompts.versions} bindings={dictionaries.bindings} recent={recent.items}
      initialBatch={typeof query.batch === "string" ? query.batch : ""} />
  </>;
}
