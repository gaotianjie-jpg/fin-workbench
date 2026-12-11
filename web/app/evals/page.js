import Link from "next/link";
import { Card, DataTable, ErrorNote, PageHeader, Stat, StatGrid } from "../../components/ui";
import { formatMs, formatNumber, formatTime, formatUsd } from "../../lib/format";
import { readBackend } from "../../lib/server";
import { percent, routeName } from "./_components/format";

export default async function Page() {
  let data;
  try {
    data = await readBackend("/evals/overview", { timeout: 8000 });
  } catch (error) {
    return <><PageHeader title="评测实验室" /><ErrorNote>{error.message}</ErrorNote></>;
  }
  const { coverage, sampling, gold, silver, spot, scorecards } = data;
  const latest = scorecards[0];
  return <>
    <PageHeader title="评测实验室" note="全课“效果怎么量”的发动机：固定的考题（金标、银标）、固定的打分办法，每次改动出一张成绩单。" />
    <StatGrid>
      <Stat label="金标" value={`${gold.reviewed_cells} / ${gold.total_cells}`} unit="格已核" tone={gold.complete ? "good" : undefined}
        hint={<Link href="/evals/gold">{gold.complete ? "看结果" : "去核定"}</Link>} />
      <Stat label="银标" value={silver.silver_total} unit="份" hint={<Link href="/evals/silver">{`日常 ${silver.daily}，留出 ${silver.holdout}；通过率 ${percent(silver.pass_rate)}`}</Link>} />
      <Stat label="银标抽检错误率" value={spot?.complete ? percent(spot.error_rate, 0) : null} hint={spot ? `抽检 ${spot.done} / ${spot.total} 份` : "还没抽检"} />
      <Stat label="最新金标 F1" value={percent(latest?.gold?.overall.f1)} hint={latest ? `${latest.prompt_version} / ${routeName(latest.route, latest.thinking)}` : "还没测过基线"} />
      <Stat label="最新银标 F1" value={percent(latest?.silver?.overall.f1)} hint={<Link href="/evals/baseline">成绩单</Link>} />
      <Stat label="错误分级清单" value={data.levels_version ? `第 ${data.levels_version} 版` : "用的是建议稿"} hint={<Link href="/evals/severity">去定级</Link>} />
    </StatGrid>
    <Card title="考题从哪儿抽：按标题分层" note={`总体是已归档原件的回购公告；只抽 ${coverage.before} 之前挂网的，之后的留作模型没见过的新数据。分层由程序按标题关键词判定，不靠模型。`}>
      <DataTable rowKey="stratum" rows={coverage.items} columns={[
        { key: "label", title: "层" },
        { key: "total", title: "全部回购公告", align: "right", render: row => formatNumber(row.total, 0) },
        { key: "share", title: "占比", align: "right", render: row => percent(row.total / coverage.total) },
        { key: "with_original", title: "已有原件", align: "right", render: row => formatNumber(row.with_original, 0) },
        { key: "eligible", title: "能进考题", align: "right", render: row => formatNumber(row.eligible, 0) },
        { key: "gold", title: "金标份数", align: "right", render: row => sampling.gold[row.stratum] ?? 0 },
        { key: "pool", title: "银标候选份数", align: "right", render: row => formatNumber(sampling.pool[row.stratum] ?? 0, 0) },
      ]} />
      <p className="plain-note">这张表就是“抽样说明”要填的数。层内随机用的种子是 {sampling.seed ?? "（还没抽）"}，同一个种子重抽出来的一模一样。
        {Object.keys(sampling.shortfall).length > 0 && ` 原件不够配额的层：${Object.entries(sampling.shortfall).map(([layer, short]) => `${coverage.items.find(item => item.stratum === layer)?.label || layer}缺 ${short} 份`).join("、")}。`}</p>
      <p className="plain-note">标题规则能归进七个有名字的层的有 {formatNumber(coverage.named, 0)} 份，占全部 {formatNumber(coverage.total, 0)} 份的 {percent(coverage.named_share)}；
        其余归“其他”（持股情况、调价、提议、通知债权人、中介意见等），这类公告里没有要抽的字段，不进考题。</p>
    </Card>
    <Card title="最近的成绩单" actions={<Link className="button small" href="/evals/baseline">一键测基线</Link>}>
      <DataTable rows={scorecards} empty="还没有成绩单。" columns={[
        { key: "created_at", title: "时间", render: row => formatTime(row.created_at) },
        { key: "version", title: "提示词 / 路由", render: row => `${row.prompt_version} / ${routeName(row.route, row.thinking)}` },
        { key: "gold", title: "金标 F1", align: "right", render: row => percent(row.gold?.overall.f1) },
        { key: "silver", title: "银标 F1", align: "right", render: row => percent(row.silver?.overall.f1) },
        { key: "fatal", title: "致命错误", align: "right", render: row => row.levels.fatal },
        { key: "cost", title: "单份费用", align: "right", render: row => formatUsd(row.timing.cost_per_doc_usd) },
        { key: "ttft", title: "首字延迟中位数", align: "right", render: row => formatMs(row.timing.ttft_ms_p50) },
      ]} />
    </Card>
  </>;
}
