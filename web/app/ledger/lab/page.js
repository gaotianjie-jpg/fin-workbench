import { ErrorNote, PageHeader } from "../../../components/ui";
import { readBackend, readBackendOr } from "../../../lib/server";
import Lab from "./Lab";

// 可以带着公告编号打开：/ledger/lab?announcement=<公告编号>；带 batch=<组号> 则直接看那一组。
export default async function Page({ searchParams }) {
  const query = await searchParams;
  let config, pricing;
  try {
    [config, pricing] = await Promise.all([readBackend("/lab/config"), readBackend("/lab/pricing")]);
  } catch (error) {
    return <><PageHeader title="单次调用实验" /><ErrorNote>{error.message}</ErrorNote></>;
  }
  const [prompts, recent, dictionaries] = await Promise.all([
    readBackendOr("/prompts/buyback_extract", { versions: [] }),
    readBackendOr("/lab/batches?kind=repeat&limit=8", { items: [] }),
    readBackendOr("/buyback/dictionaries", { versions: [] }),
  ]);
  return <>
    <PageHeader title="单次调用实验" note="把同一份回购公告连抽几次：看每次用了多少 token、等了多久、花了多少钱，几次抽出来的字段是不是一样。每次调用都能点开看请求和返回的 JSON。" />
    <Lab config={config} pricing={pricing} versions={prompts.versions} recent={recent.items} dictionaries={dictionaries.versions || []}
      initialAnnouncement={typeof query.announcement === "string" ? query.announcement : ""}
      initialBatch={typeof query.batch === "string" ? query.batch : ""} />
  </>;
}
