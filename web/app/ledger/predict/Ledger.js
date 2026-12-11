"use client";

import { useState } from "react";
import { Button, Card, DataTable, EmptyState, ErrorNote, Field, Stat, StatGrid, Tag } from "../../../components/ui";
import { formatTime } from "../../../lib/format";
import { acceptance, download, fixedRules, num, pct, pools, ruleText } from "../../../lib/predict";
import ScoreTable from "../Scores";
import { useAction } from "../useAction";

function Calibration({ rows, horizon }) {
  const group = rows.find(r => r.horizon === horizon);
  if (!group?.n) return <EmptyState>这个期限还没有已揭晓的配对样本。</EmptyState>;
  const bins = group.model.bins;
  const points = bins.filter(b => b.n);
  const x = n => 48 + n * 244, y = n => 180 - n * 150;
  return <div className="calibration">
    <svg viewBox="0 0 320 225" role="img" aria-label="校准曲线，横轴为报出的概率，纵轴为实际跑赢比例">
      <text x="4" y="15">实际跑赢</text>
      <path d="M48 30 V180 H292" fill="none" stroke="currentColor" />
      <path d="M48 180 L292 30" fill="none" stroke="#829491" strokeDasharray="4 4" />
      {[0, .5, 1].map(n => <g key={n}><text x="43" y={y(n)+4} textAnchor="end">{pct(n)}</text>
        <text x={x(n)} y="198" textAnchor="middle">{pct(n)}</text></g>)}
      <polyline points={points.map(b => x(b.forecast) + "," + y(b.actual)).join(" ")}
        fill="none" stroke="var(--accent)" strokeWidth="2" />
      {points.map(b => <circle key={b.low} cx={x(b.forecast)} cy={y(b.actual)} r="4" fill="var(--accent)">
        <title>{pct(b.forecast) + " → " + pct(b.actual) + "，" + b.n + " 份"}</title></circle>)}
      <text x="290" y="219" textAnchor="end">报出的概率</text>
    </svg>
    <DataTable rows={bins} rowKey="low" columns={[
      {key:"low", title:"概率档", render:b=>pct(b.low)+" 至 "+pct(b.high)},
      {key:"n", title:"样本数"}, {key:"forecast", title:"平均报出",render:b=>pct(b.forecast)},
      {key:"actual",title:"实际跑赢",render:b=>pct(b.actual)},
    ]} />
  </div>;
}

export default function Ledger({ initial }) {
  const {data, busy, error, message, act} = useAction(initial, "ledger");
  const [horizon, setHorizon] = useState(20), [source, setSource] = useState("replay");
  const [drill, setDrill] = useState(null), [check, setCheck] = useState(null);
  const [pool, setPool] = useState(initial.rule.choices.pool);
  const [limit, setLimit] = useState(initial.rule.choices.calibration_limit_pp);
  const [note, setNote] = useState(initial.rule.note || "");
  const {live, rule} = data, chain = live.chain;
  const locked = busy || data.replaying;
  return <>
    {error && <ErrorNote>{error}</ErrorNote>}{message && <p role="status">{message}</p>}
    <Card title="事前登记与到期结算" actions={<Tag tone={!chain.rows ? "neutral" : chain.ok ? "good" : "bad"}>
      {!chain.rows ? "等待首次登记" : chain.ok ? "校验链正常" : "校验链异常 · 第 " + chain.first_broken + " 行"}</Tag>}>
      <StatGrid><Stat label="实时登记" value={live.registered} unit="条" />
        <Stat label="已经结算" value={live.settled} unit="条" />
        <Stat label={live.drills.source === "live" ? "实时副本篡改查出率" : "回放副本篡改查出率"}
          value={pct(live.drills.rate)} hint={live.drills.detected_count + " / " + live.drills.attempts + " 次演练"} /></StatGrid>
      <div className="card-actions">
        <Button disabled={busy} onClick={() => act("verify", {}, v => v.rows ? (v.ok ? "逐行复算一致，共 " + v.rows + " 行。" : "第 " + v.first_broken + " 行起失信。") : "账本为空。")}>核验正式账本</Button>
        <Button disabled={locked} onClick={() => act("drill", {method:"POST"}, r => {setDrill(r); return "演练副本已检查。";})}>模拟篡改</Button>
        <Button disabled={busy} onClick={() => act("recheck", {}, r => {setCheck(r); return "已用行情复算 " + r.checked + " 条，差异 " + r.mismatches.length + " 条。";})}>复算结算</Button>
      </div>
      {drill && <p role="status"><Tag tone="bad">演练副本红灯</Tag> {drill.source === "live" ? "实时账本拷贝" : "历史回放构造的演练链"}中，第 {drill.tampered_row} 行概率由 {pct(drill.old_probability)} 变为 {pct(drill.new_probability)}。校验定位到第 {drill.first_broken} 行，从这里起 {drill.affected} 行失去可信前缀。</p>}
      {!!check?.mismatches.length && <DataTable rows={check.mismatches} rowKey="ledger_id" columns={[{key:"ledger_id",title:"行号"},{key:"reason",title:"差异"}]} />}
    </Card>
    <Card title="概率预测成绩" note="布里尔分数是每条预测概率与 0 或 1 的距离平方后取平均。分数越低越好。">
      <h3>历史回放 · 验证段</h3><ScoreTable rows={data.replay} />
      <h3>实时账本 · 已结算</h3><ScoreTable rows={live.scores} />
    </Card>
    <Card title="校准曲线" note="每 10 个百分点一档。点离对角线越远，报出的把握与实际发生率差得越大。总偏差按各档样本数加权。">
      <div className="card-actions"><Field label="样本来源"><select value={source} onChange={e => setSource(e.target.value)}>
        <option value="replay">历史回放</option><option value="live">实时结算</option></select></Field>
        <Field label="预测期限"><select value={horizon} onChange={e => setHorizon(Number(e.target.value))}>
          {[1,5,20].map(h => <option key={h} value={h}>{h} 个交易日</option>)}</select></Field></div>
      <Calibration rows={source === "replay" ? data.replay : live.scores} horizon={horizon} />
    </Card>
    <Card title="最近的登记与结算">
      <DataTable rows={live.recent} empty="尚无实时登记。错过首个收盘的历史公告只能进入历史回放。" columns={[
        {key:"id",title:"行号"},{key:"security_code",title:"证券"},{key:"registered_at",title:"登记时间",render:r=>formatTime(r.registered_at)},
        {key:"entry_date",title:"起算收盘日"},{key:"horizon_days",title:"期限（天）"},{key:"probability",title:"预测概率",render:r=>pct(r.probability)},
        {key:"model_version",title:"模型版本"},{key:"settled_at",title:"结算时间",render:r=>formatTime(r.settled_at)},
        {key:"stock_return",title:"个股收益",render:r=>pct(r.stock_return)},{key:"industry_return",title:"行业收益",render:r=>pct(r.industry_return)},
        {key:"brier_error",title:"单笔误差",render:r=>num(r.brier_error)}]} />
    </Card>
    <Card title="账本规则卡" note={rule.id ? "已保存版本 " + rule.id + " · " + formatTime(rule.created_at) : "以下是建议口径，保存后按此登记。"}>
      <ol>{fixedRules.map(r => <li key={r}>{r}</li>)}</ol>
      <form onSubmit={e => {e.preventDefault(); act("rule", {method:"POST", body:{pool,calibration_limit_pp:Number(limit),note}},
        r => "规则已保存为第 " + r.id + " 版。");}}>
        <div className="card-actions"><Field label="登记范围"><select value={pool} onChange={e=>setPool(e.target.value)}>
          {Object.entries(pools).map(([v,t])=><option key={v} value={v}>{t}</option>)}</select></Field>
          <Field label="允许的 20 日校准偏差（百分点）"><input type="number" min=".01" max="100" step=".01" required value={limit} onChange={e=>setLimit(e.target.value)} /></Field></div>
        <Field label="我的规则说明"><textarea maxLength={1200} value={note} onChange={e=>setNote(e.target.value)} /></Field>
        <p>验收还要求封存段模型分低于历史平均，正式账本副本篡改查出率为 100%。</p>
        <div className="card-actions"><Button variant="primary" type="submit" disabled={locked}>保存规则</Button>
          <Button onClick={()=>download("账本规则卡.md",ruleText(rule))}>导出账本规则卡</Button>
          <Button onClick={()=>download("预测模型验收单.md",acceptance(data,check))}>导出预测模型验收单</Button></div>
      </form>
    </Card>
  </>;
}
