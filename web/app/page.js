import { Card, EmptyState, PageHeader, Stat, StatGrid, Tag } from "../components/ui";
import { formatNumber, formatTime } from "../lib/format";
import { readBackendOr, serviceHealth } from "../lib/server";

const STAGES = { parse: "解析", extract: "抽取", retrieve: "检索", qa: "问答", agent: "小侦探", adoption: "业务采纳", predict: "预测" };

export default async function Home() {
  const [services, effects] = await Promise.all([serviceHealth(), readBackendOr("/effects?history=1", null)]);
  const groups = new Map();
  for (const item of effects?.items || []) {
    if (!groups.has(item.stage)) groups.set(item.stage, []);
    groups.get(item.stage).push(item);
  }
  return <>
    <PageHeader title="首页" note="各环节的效果数字和服务健康状态" />
    <Card title="效果数字" note="每一课量出来的质量、速度、成本都登记在这里，显示的是每个指标最新的一次。">
      {effects == null ? <EmptyState>效果数字暂不可读，请检查后端和数据库。</EmptyState>
        : groups.size === 0 ? <EmptyState>还没有登记过效果数字。</EmptyState>
        : [...groups].map(([stage, items]) => <div key={stage} className="stage">
          <h3>{STAGES[stage] || stage}</h3>
          <StatGrid>{items.map(item => <Stat key={item.metric} label={item.metric}
            value={formatNumber(item.latest.value, 4)} unit={item.unit}
            hint={[item.latest.version, item.latest.sample_size != null && `样本 ${item.latest.sample_size}`,
              item.latest.lesson != null && `第 ${item.latest.lesson} 课`, formatTime(item.latest.recorded_at)].filter(Boolean).join(" · ")} />)}
          </StatGrid>
        </div>)}
    </Card>
    <Card title="服务健康状态" actions={<a className="button small" href="/">刷新状态</a>}>
      <ul className="services">{services.map(({ name, ok }) =>
        <li key={name}><span>{name}</span><Tag tone={ok ? "good" : "bad"}>{ok ? "正常" : "探测失败"}</Tag></li>
      )}</ul>
    </Card>
  </>;
}
