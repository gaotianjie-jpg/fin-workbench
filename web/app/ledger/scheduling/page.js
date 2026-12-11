import { ErrorNote, PageHeader } from "../../../components/ui";
import { readBackend } from "../../../lib/server";
import Panel from "./Panel";

export default async function Page() {
  let data, error;
  try { data = await readBackend("/scheduling/status", { timeout: 15000 }); }
  catch (failure) { error = failure.message; }
  return <>
    <PageHeader title="调度" />
    {data ? <Panel initial={data} /> : <ErrorNote>{error}</ErrorNote>}
  </>;
}
