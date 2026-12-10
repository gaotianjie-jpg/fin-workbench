import { ErrorNote, PageHeader } from "../../../../../components/ui";
import { readBackend } from "../../../../../lib/server";
import SpotReviewer from "./SpotReviewer";

export default async function Page({ params }) {
  const { batch, id } = await params;
  let doc;
  try {
    doc = await readBackend(`/evals/silver/spot/${encodeURIComponent(batch)}/${encodeURIComponent(id)}`, { timeout: 8000 });
  } catch (error) {
    return <><PageHeader title="银标抽检" /><ErrorNote>{error.message}</ErrorNote></>;
  }
  return <>
    <PageHeader title="银标抽检" note="这一份是两家模型抽得一模一样的答案。逐格对原件，对的点“对”，错的点“错”并写一句错在哪。" />
    <SpotReviewer key={doc.announcement_id} doc={doc} />
  </>;
}
