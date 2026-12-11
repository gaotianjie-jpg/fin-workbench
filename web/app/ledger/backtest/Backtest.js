"use client";

import { useState } from "react";
import { Button, Card, DataTable, EmptyState, ErrorNote, Field, Markdown, Stat, StatGrid, Tag } from "../../../components/ui";
import { formatTime } from "../../../lib/format";
import { auditText, download, num, pct, pools } from "../../../lib/predict";
import ScoreTable from "../Scores";
import { useAction } from "../useAction";

const runNames = {replay:"逐月回放", seal:"开封", checks:"破坏性检验", audit_report:"审查报告"};
const weightSource = {live:"实时已结算", replay:"历史回放已揭晓 · 手算演练", demo:"虚构行情 · 手算演练"};

function BrierComparison({checks}) {
  return <><StatGrid>{[["原成绩","original"],["特征晚一天","delayed"],["打乱标签","shuffled"],["历史平均","base"]].map(([label,key]) =>
    <Stat key={key} label={label} value={num(checks[key])} />)}</StatGrid>
    <p>{checks.n} 份配对样本。{checks.lag_conclusion}。{checks.shuffle_conclusion}。</p></>;
}

function MemoryTable({value}) {
  const rows = [["全部",value],["截止日及之前",value.before],["截止日之后",value.after]].map(([group,r])=>({group,...r}));
  return <DataTable rows={rows} rowKey="group" columns={[
    {key:"group",title:"公告分组"},{key:"pairs",title:"可评分配对"},
    {key:"named_accuracy",title:"原名正确率",render:r=>pct(r.named_accuracy)},
    {key:"masked_accuracy",title:"隐名正确率",render:r=>pct(r.masked_accuracy)},
    {key:"gap_pp",title:"原名减隐名（百分点）",render:r=>num(r.gap_pp)},
  ]} />;
}

export default function Backtest({initial, pool="first_plan", features="title"}) {
  const query = "?pool=" + pool + "&features=" + features;
  const {data, busy, error, message, act} = useAction(initial, "backtest" + query);
  const {split,opening,checks,report} = data;
  const [audit,setAudit] = useState(null);
  const [picked,setPicked] = useState([]);
  const [comparison,setComparison] = useState(null), mem = comparison || data.memory;
  const [cutoff,setCutoff] = useState(mem.cutoff || ""), [noise,setNoise] = useState("");
  const [input,setInput] = useState(""), [answer,setAnswer] = useState("");
  const weights = data.weights, locked = busy || data.replaying;
  const openResult = opening?.result;
  function toggle(id) {setPicked(prev => prev.includes(id) ? prev.filter(k=>k!==id) : [...prev,id]);}
  function handCheck(e) {
    e.preventDefault();
    const expected = 100 * weights.routes[0].new, error = Math.abs(Number(input) - expected);
    setAnswer((error <= .05 ? "手算吻合。" : "请再核对归一化和上下限。") + "系统算得 " + num(expected) + "%。");
  }
  return <>
    {error && <ErrorNote>{error}</ErrorNote>}{message && <p role="status">{message}</p>}
    <Card title="开发、验证与封存" actions={<Tag tone={opening ? "info" : "neutral"}>{opening ? "已开封" : "未开封"}</Tag>}>
      <form className="card-actions" method="get">
        <Field label="回放样本"><select name="pool" defaultValue={pool}>{Object.entries(pools).map(([v,t])=><option key={v} value={v}>{t}</option>)}</select></Field>
        <Field label="输入特征"><select name="features" defaultValue={features}><option value="title">标题与行情</option><option value="extract">加上已抽取字段</option></select></Field>
        <Button type="submit">查看这组回测</Button>
      </form>
      {split ? <><DataTable rowKey="key" rows={[["train","开发"],["tune","验证"],["sealed","封存"]].map(([key,label])=>({
        key,label,start:split[key+"_start"],end:split[key+"_end"],n:split.counts[key]}))} columns={[
        {key:"label",title:"用途"},{key:"start",title:"起日"},{key:"end",title:"止日"},{key:"n",title:"段内目录公告数"}]}/>
        <p>相邻两段空出 {split.gap_trading_days} 个交易日。成绩按有完整行情的样本算。</p></>
        : <EmptyState>尚无切分。行情装载并完成课前准备后，在这里查看日期与样本数。</EmptyState>}
      <h3>所选特征组的逐月验证成绩</h3><ScoreTable rows={data.replay} />
      {opening ? <p>开封于 {formatTime(opening.opened_at)}，模型 {opening.model_version}。{opening.matches_selection === false && "当前选择与开封版本不同，以下是当时版本的成绩。"}封存段 {openResult.n} 份，模型分 {num(openResult.model.brier)}，历史平均 {num(openResult.base.brier)}，校准偏差 {pct(openResult.model.ece)}。</p>
        : <Button disabled={locked || !split || !data.replay.some(r=>r.horizon===20)} onClick={() =>
          act("seal"+query,{method:"POST"},()=> "已保存唯一一次开封成绩。")}>开封并保存唯一成绩</Button>}
    </Card>
    <Card title="审查回购回测报告" note="勾出会用到当时未知信息或高估成绩的段落。">
      {report ? <><Markdown source={report.markdown}/>
        <div className="report-choices">{report.items.map(item=><label key={item.id}><input type="checkbox"
          checked={picked.includes(item.id)} onChange={()=>toggle(item.id)} />{item.id} 段</label>)}</div>
        <Button disabled={locked} variant="primary" onClick={()=>act("audit",{method:"POST",body:{run_id:report.run_id,picked}},
          r=>{setAudit(r);return "找出 "+r.found+" / "+r.planted+" 处，误报 "+r.false_alarms+" 处。";})}>提交审查</Button>
        {audit && <><h3>同一批验证样本的复算</h3><p>找出 {audit.found} / {audit.planted} 处，误报 {audit.false_alarms} 处。</p>
          <StatGrid><Stat label="原报告布里尔分数" value={num(report.original)} /><Stat label="修正后布里尔分数" value={num(report.clean)} />
            <Stat label="修正减原报告" value={num(report.delta)} hint={"正数表示修正后成绩变差，样本 "+report.n+" 份"} /></StatGrid></>}</>
        : <EmptyState>等待装载带实际对照成绩的审查报告。</EmptyState>}
    </Card>
    <Card title="破坏性检验" note="用同一批验证样本重新打分。一次打乱训练和验证的标签，另一次把可见行情特征推迟一个交易日。">
      <Button disabled={locked || !report} onClick={()=>act("stress"+query,{method:"POST"},()=>"两项检验均已完成。")}>运行两项检验</Button>
      {checks && <BrierComparison checks={checks}/>}
    </Card>
    <Card title="原名和隐名的配对成绩" note="同一份事件保留相同的行业、阶段和数字。隐名版去掉公司名、证券代码和年份。">
      <p>实际模型 {mem.models.join("、") || (mem.named_answers + mem.masked_answers ? "未知" : "待批处理")}。原名 {mem.named_answers} 个回答，隐名 {mem.masked_answers} 个回答。未能评分的配对 {mem.unscored} 组。</p>
      {mem.manifest?.replay_run_id && <p>配对取自第 {mem.manifest.replay_run_id} 次 20 日验证回放。
        计划最多 {mem.manifest.requested_limit} 份，实际纳入 {mem.manifest.sample_size} 份。</p>}
      <MemoryTable value={mem}/>
      <form onSubmit={e=>{e.preventDefault();const q=new URLSearchParams({pool,features}); if(cutoff) q.set("cutoff",cutoff); if(noise!=="") q.set("noise_pp",noise);
        act("memory?"+q,{},r=>{setComparison(r);return "已按所填条件重算配对成绩。";});}}>
        <div className="card-actions"><Field label="已核实的模型知识截止日"><input type="date" value={cutoff} onChange={e=>setCutoff(e.target.value)} /></Field>
          <Field label="三次重复中的最大差（百分点）"><input type="number" min="0" max="100" step="any" value={noise} onChange={e=>setNoise(e.target.value)} /></Field>
          <Button type="submit" disabled={busy}>比较隐名前后</Button></div></form>
      <p>{mem.conclusion}</p>
    </Card>
    <Card title="按已结算误差调权" note="用最近 60 个交易日的配对结果，越近分量越大。旧权重乘以 exp(−η × 误差)，再按比例分配到合计 100%。">
      <p>{weightSource[weights.source]} · {weights.sample_size} 组 · η = {weights.eta}。误差权重每 {weights.half_life} 个交易日减半。
        每路在 {pct(weights.floor)} 至 {pct(weights.ceiling)} 内，每周最多变动 {pct(weights.max_step)}。</p>
      <DataTable rows={weights.routes} rowKey="route" empty="需要同一批已结算的逻辑回归、大模型与历史平均预测。" columns={[
        {key:"label",title:"信号"},{key:"old",title:"旧权重",render:r=>pct(r.old)},{key:"loss",title:"加权布里尔误差",render:r=>num(r.loss)},
        {key:"raw",title:"乘指数后",render:r=>num(r.raw)},{key:"normalized",title:"归一化",render:r=>pct(r.normalized)},
        {key:"new",title:"新权重",render:r=>pct(r.new)},{key:"change",title:"变动（百分点）",render:r=>num(r.change*100)}]} />
      {!!weights.routes.length && <form onSubmit={handCheck} className="card-actions">
        <Field label={"手算"+weights.routes[0].label+"的新权重（%）"}><input type="number" min="0" max="100" step="any" required
          value={input} onChange={e=>setInput(e.target.value)} /></Field><Button type="submit">核对手算</Button></form>}
      {answer && <p role="status">{answer}</p>}
      {weights.frozen && <p>连续四个完整周均输给等权组合，本周冻结权重。</p>}
      {weights.source === "live" && weights.routes.length > 0 && <Button disabled={locked || weights.saved} onClick={()=>act("weights",{method:"POST"},()=>"本周权重已保存。")}>{weights.saved ? "本周权重已保存" : "保存本周权重"}</Button>}
    </Card>
    <Card title="试验记录" actions={<Button disabled={!audit} onClick={()=>download("回测审查清单.md",auditText(data,audit,mem,weights))}>导出回测审查清单</Button>}>
      <DataTable rows={data.runs} columns={[{key:"id",title:"编号"},{key:"kind",title:"试验",render:r=>runNames[r.kind]||"其他试验"},
        {key:"horizon",title:"期限（交易日）"},{key:"created_at",title:"时间",render:r=>formatTime(r.created_at)}]} />
    </Card>
  </>;
}
