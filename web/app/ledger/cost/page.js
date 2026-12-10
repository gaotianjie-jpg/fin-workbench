import { ErrorNote, PageHeader } from "../../../components/ui";
import { readBackend, readBackendOr } from "../../../lib/server";
import Cost from "./Cost";

// 带 batch=<组号> 打开，就把那一组实验实测的 token 数带进来。
export default async function Page({ searchParams }) {
  const query = await searchParams;
  let pricing;
  try {
    pricing = await readBackend("/lab/pricing");
  } catch (error) {
    return <><PageHeader title="成本测算" /><ErrorNote>{error.message}</ErrorNote></>;
  }
  const [recent, bursts, keys] = await Promise.all([
    readBackendOr("/lab/batches?kind=repeat&limit=20", { items: [] }),
    readBackendOr("/lab/batches?kind=burst&limit=1", { items: [] }),
    readBackendOr("/gateway/keys", { keys: [] }, { timeout: 8000 }),
  ]);
  return <>
    <PageHeader title="成本测算" note="单份费用 = 输入 token × 输入单价 + 输出 token × 输出单价；一年的账 = 单份费用 × 一年的份数。token 数用实验页实测的，单价用百炼官网标价。" />
    <Cost initialPricing={pricing} recent={recent.items} latestBurst={bursts.items[0]?.id || ""}
      appKey={(keys.keys || []).find(item => item.is_app) || null} initialBatch={typeof query.batch === "string" ? query.batch : ""} />
  </>;
}
