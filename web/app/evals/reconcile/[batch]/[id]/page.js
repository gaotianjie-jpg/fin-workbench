import { ErrorNote, PageHeader } from "../../../../../components/ui";
import { readBackend } from "../../../../../lib/server";
import Judge from "./Judge";

export default async function Page({ params }) {
  const { batch, id } = await params;
  let doc;
  try {
    doc = await readBackend(`/evals/reconcile/${encodeURIComponent(batch)}/${encodeURIComponent(id)}`, { timeout: 8000 });
  } catch (error) {
    return <><PageHeader title="对表：判这一份" /><ErrorNote>{error.message}</ErrorNote></>;
  }
  return <>
    <PageHeader title="对表：判这一份" note="逐格对原件，对的点“对”，错的点“错”。空着的格，原文真的没写才算对。" />
    <Judge key={doc.announcement_id} doc={doc} />
  </>;
}
