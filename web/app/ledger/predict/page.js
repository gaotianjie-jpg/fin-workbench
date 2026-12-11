import { PageHeader, ErrorNote } from "../../../components/ui";
import { readBackend } from "../../../lib/server";
import Ledger from "./Ledger";

export default async function Page() {
  let data, failure;
  try { data = await readBackend("/predict/ledger", { timeout: 30000 }); }
  catch (error) { failure = error.message; }
  return <><PageHeader title="预测账本" note="股份回购后，个股跑赢所属申万一级行业的概率" />
    {failure ? <ErrorNote>{failure}</ErrorNote> : <Ledger initial={data} />}
  </>;
}
