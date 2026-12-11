import { DataTable } from "../../components/ui";
import { gain, num, pct } from "../../lib/predict";

export default function ScoreTable({ rows }) {
  return <DataTable rowKey="horizon" rows={rows} empty="还没有可评分的样本。"
    columns={[
      {key: "horizon", title: "期限", render: r => r.horizon + " 日"},
      {key: "n", title: "已揭晓"},
      {key: "model", title: "模型布里尔分数", render: r => num(r.model.brier)},
      {key: "base", title: "历史平均分数", render: r => num(r.base.brier)},
      {key: "gain", title: "相对改进", render: r => pct(gain(r.model.brier, r.base.brier))},
      {key: "ece", title: "模型校准偏差", render: r => pct(r.model.ece)},
      {key: "bEce", title: "基准校准偏差", render: r => pct(r.base.ece)},
    ]} />;
}
