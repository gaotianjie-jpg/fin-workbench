import { ErrorNote, PageHeader } from "../../../components/ui";
import { readBackend } from "../../../lib/server";
import Editor from "./Editor";

export default async function Page() {
  let list;
  try {
    list = await readBackend("/evals/levels");
  } catch (error) {
    return <><PageHeader title="错误分级清单" /><ErrorNote>{error.message}</ErrorNote></>;
  }
  return <>
    <PageHeader title="错误分级清单"
      note="错和错不一样：单位差一万倍和少选一个用途，在 F1 里扣的分一样多，代价差几个数量级。按“错了以后下游会怎样”给每种错定级：致命、严重、一般。致命错误条数只许减、不许增。" />
    <Editor initial={list} />
  </>;
}
