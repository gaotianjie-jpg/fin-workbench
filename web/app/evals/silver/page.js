import { Card, DataTable, ErrorNote, PageHeader, Stat, StatGrid } from "../../../components/ui";
import { formatUsd } from "../../../lib/format";
import { readBackend } from "../../../lib/server";
import { percent, STRATA } from "../_components/format";
import Spot from "./Spot";

export default async function Page() {
  let data;
  try {
    data = await readBackend("/evals/silver", { timeout: 8000 });
  } catch (error) {
    return <><PageHeader title="银标和抽检" /><ErrorNote>{error.message}</ErrorNote></>;
  }
  const { stats, spot } = data;
  return <>
    <PageHeader title="银标和抽检"
      note="银标不靠人核：同一份公告让两家模型各抽一遍，两份都通过程序核对、而且八格完全一样，才算一份银标。" />
    <Card title="银标是怎么来的" note={stats.prompt_version
      ? `提示词 ${stats.prompt_version}；主力 ${stats.main_route}，第二家 ${stats.second_route}。主力核对没过的不再送第二家。`
      : "还没有生成。请主控跑 make lesson-03-prepare。"}>
      <StatGrid>
        <Stat label="送去抽的公告" value={stats.sent} unit="份" hint={`候选池 ${stats.pool} 份`} />
        <Stat label="主力核对全过" value={stats.main_verified} unit="份" />
        <Stat label="两家都核对全过" value={stats.both_verified} unit="份" />
        <Stat label="逐字段一致（银标）" value={stats.agreed_count} unit="份" tone="good" />
        <Stat label="通过率" value={percent(stats.pass_rate)} hint="银标份数 ÷ 送抽份数" />
        <Stat label="日常 / 留出" value={`${stats.daily} / ${stats.holdout}`} hint="留出那份平时不看，打版本号前跑一次" />
        <Stat label="生成花费" value={formatUsd(stats.cost_usd)} hint={`${stats.cost_known} / ${stats.cost_calls} 次调用有费用数据`} />
      </StatGrid>
      <p className="plain-note">银标有三个天生的偏差：只留下两家都觉得好抽的公告，偏容易；主力模型参与了出题，考它自己占便宜；
        两家一起错的格会罚改对了的新版本。所以银标只看变化方向，对外效果以金标为准。</p>
      <div className="split">
        <div><h3>两家都过了核对却不一致，差在哪个字段</h3>
          <DataTable rowKey="field" rows={stats.differs} columns={[
            { key: "label", title: "字段" }, { key: "count", title: "不一致的次数", align: "right" }]} /></div>
        <div><h3>银标各层份数</h3>
          <DataTable rowKey="stratum" rows={stats.strata} empty="还没有银标。" columns={[
            { key: "stratum", title: "层", render: row => STRATA[row.stratum] || row.stratum },
            { key: "n", title: "份数", align: "right" }]} /></div>
      </div>
    </Card>
    <Spot initial={spot} hasSilver={stats.daily > 0} />
  </>;
}
