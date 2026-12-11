import { PageHeader, ErrorNote } from "../../../components/ui";
import { readBackend } from "../../../lib/server";
import Backtest from "./Backtest";

export default async function Page({searchParams}) {
  const params = await searchParams;
  const pool = params.pool === "all" ? "all" : "first_plan";
  const features = params.features === "extract" ? "extract" : "title";
  let data, failure;
  try { data = await readBackend("/predict/backtest?pool=" + pool + "&features=" + features, { timeout: 30000 }); }
  catch (error) { failure = error.message; }
  return <><PageHeader title="回测审查" note="按公告可用时间切分样本，记录每次试验和唯一一次开封。" />
    {failure ? <ErrorNote>{failure}</ErrorNote> : <Backtest key={pool + features} pool={pool} features={features} initial={data} />}
  </>;
}
