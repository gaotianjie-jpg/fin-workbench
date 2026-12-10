import { ErrorNote, PageHeader } from "../../../components/ui";
import { readBackend } from "../../../lib/server";
import Panel from "./Panel";

export default async function Page() {
  let options, cards, silver;
  try {
    [options, cards, silver] = await Promise.all([
      readBackend("/evals/options"), readBackend("/evals/scorecards?limit=30", { timeout: 8000 }),
      readBackend("/evals/silver", { timeout: 8000 }),
    ]);
  } catch (error) {
    return <><PageHeader title="成绩单" /><ErrorNote>{error.message}</ErrorNote></>;
  }
  return <>
    <PageHeader title="成绩单" note="每次改动出一张：质量（F1、致命错误）、金标分和银标分的差距、速度、成本。以后每一课都拿它和基线比。" />
    <Panel options={options} cards={cards.items} views={silver.holdout_views} />
  </>;
}
