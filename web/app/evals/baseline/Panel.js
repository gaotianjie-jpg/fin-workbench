"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { Button, Card, DataTable, ErrorNote } from "../../../components/ui";
import { api } from "../../../lib/client";
import { formatMs, formatTime, formatUsd } from "../../../lib/format";
import { percent, routeName } from "../_components/format";
import { Scorecard } from "../_components/Scorecard";
import { defaultTarget, TargetPicker } from "../_components/TargetPicker";
import { JobProgress, useJob } from "../_components/useJob";

// 一键测基线：选版本和路由，金标加日常银标各跑一遍，出成绩单。下面是历次成绩单和"留出那份只看一次"。
export default function Panel({ options, cards, views, lesson = 3 }) {
  const router = useRouter();
  const [target, setTarget] = useState(() => defaultTarget(options));
  const [card, setCard] = useState(cards[0] || null);
  const [fresh, setFresh] = useState(false);
  const baseline = useJob({ kind: "baseline", onDone: result => { setCard(result); router.refresh(); } });
  const [holdout, setHoldout] = useState(null);
  const [asking, setAsking] = useState(false);
  const reveal = useJob({ kind: "holdout", onDone: result => { setHoldout(result); router.refresh(); } });
  const [openError, setOpenError] = useState("");

  async function open(id) {
    setOpenError("");
    try { setCard(await api(`/evals/scorecards/${id}`)); } catch (failure) { setOpenError(failure.message); }
  }

  async function look() {
    setAsking(false);
    const started = await reveal.start("/evals/holdout/reveal", target);
    if (started?.already) setHoldout({ already: true, ...started.view });
  }

  return <>
    <Card title="一键测基线" note="同一版已经跑过的不会重跑（不重复花钱），只按现在的金标、银标答案重新打分；勾上“重新真跑一遍”才会再调模型，用来量两遍之间的波动。">
      <div className="filters">
        <TargetPicker options={options} value={target} onChange={setTarget} disabled={baseline.busy} />
        <label className="row-gap"><input type="checkbox" checked={fresh} onChange={event => setFresh(event.target.checked)} />重新真跑一遍</label>
        <div className="filter-actions"><Button variant="primary" disabled={baseline.busy}
          onClick={() => baseline.start(`/evals/baseline?lesson=${lesson}`, { ...target, fresh })}>{baseline.busy ? "正在跑…" : "一键测基线"}</Button></div>
      </div>
      {baseline.error && <ErrorNote>{baseline.error}</ErrorNote>}
      <JobProgress job={baseline.job} estimate={baseline.started?.estimate} />
      {card?.stopped && <ErrorNote>没跑完：{card.stopped}。再点一次接着跑。</ErrorNote>}
    </Card>
    {card && <Card title="成绩单"><Scorecard card={card} explain={options.explain} usdCny={options.usd_cny} /></Card>}
    <Card title="留出的那份银标：只看一次" note="平时调提示词不看它。打版本号前跑一次，只看分数、不看错例；它和日常那份差不多，说明进步在没见过的题上也成立。">
      <div className="row-gap">
        <span>对 <strong>{target.prompt_version} / {routeName(target.route, target.thinking)}</strong></span>
        <Button disabled={reveal.busy || asking} onClick={() => setAsking(true)}>{reveal.busy ? "正在跑…" : "看留出那份的分数"}</Button>
      </div>
      {asking && <div className="warn-note row-gap" role="alertdialog" aria-label="确认看留出那份">
        <span>{target.prompt_version} / {routeName(target.route, target.thinking)} 的留出分只能看这一次，看过就记录在案。现在看吗？</span>
        <Button small variant="primary" onClick={look}>现在看</Button>
        <Button small variant="ghost" onClick={() => setAsking(false)}>先不看</Button>
      </div>}
      {reveal.error && <ErrorNote>{reveal.error}</ErrorNote>}
      <JobProgress job={reveal.job} />
      {holdout && <div className={holdout.already ? "warn-note" : "ok-note"}>
        {holdout.already ? `已经看过了：${formatTime(holdout.created_at)} 看的，不再重跑。` : "这是第一次看，已记录在案。"}
        　留出那份 F1 <strong>{percent(holdout.scores.overall.f1)}</strong>（{holdout.scores.docs} 份；抽得准 {percent(holdout.scores.overall.precision)}，抽得全 {percent(holdout.scores.overall.recall)}）
      </div>}
      <DataTable rows={views} empty="还没有人看过留出那份。" columns={[
        { key: "created_at", title: "什么时候看的", render: row => formatTime(row.created_at) },
        { key: "version", title: "看的是哪一版", render: row => `${row.prompt_version} / ${routeName(row.route, row.thinking)}` },
        { key: "f1", title: "留出那份 F1", align: "right", render: row => percent(row.scores.overall.f1) },
        { key: "docs", title: "份数", align: "right", render: row => row.scores.docs },
        { key: "cost", title: "这一次花费", align: "right", render: row => formatUsd(row.scores.cost_total) },
        { key: "ms", title: "单份耗时中位数", align: "right", render: row => formatMs(row.scores.total_ms_p50) },
      ]} />
    </Card>
    <Card title="历次成绩单" note="点一行看那一张。">
      {openError && <ErrorNote>{openError}</ErrorNote>}
      <DataTable rows={cards} activeKey={card?.id} onRowClick={row => open(row.id)} empty="还没有成绩单。" columns={[
        { key: "id", title: "#", width: "3rem" },
        { key: "created_at", title: "时间", render: row => formatTime(row.created_at) },
        { key: "version", title: "提示词 / 路由", render: row => <>{row.prompt_version} / {routeName(row.route, row.thinking)}<small>{row.label}</small></> },
        { key: "gold", title: "金标 F1", align: "right", render: row => percent(row.gold?.overall.f1) },
        { key: "silver", title: "银标 F1", align: "right", render: row => percent(row.silver?.overall.f1) },
        { key: "fatal", title: "致命", align: "right", render: row => row.levels.fatal },
        { key: "cost", title: "单份费用", align: "right", render: row => formatUsd(row.timing.cost_per_doc_usd) },
        { key: "ttft", title: "首字延迟", align: "right", render: row => formatMs(row.timing.ttft_ms_p50) },
        { key: "total", title: "总耗时", align: "right", render: row => formatMs(row.timing.total_ms_p50) },
      ]} />
    </Card>
  </>;
}
