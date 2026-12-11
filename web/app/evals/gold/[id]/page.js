import { ErrorNote, PageHeader } from "../../../../components/ui";
import { readBackend } from "../../../../lib/server";
import Reviewer from "./Reviewer";

export default async function Page({ params }) {
  const { id } = await params;
  let doc;
  try {
    doc = await readBackend(`/evals/gold/${encodeURIComponent(id)}`, { timeout: 8000 });
  } catch (error) {
    return <><PageHeader title="金标核定" /><ErrorNote>{error.message}</ErrorNote></>;
  }
  return <>
    <PageHeader title="金标核定" note="逐格对照原件：预填的值是模型抽的，其中有几格是故意改错的。" />
    <Reviewer key={doc.announcement_id} doc={doc} />
  </>;
}
