"""从系统实际记录导出讲义要求的设计和演练结果。"""

from datetime import datetime

from backend.common import effects
from backend.common.context import SHANGHAI

from .schema import LABELS


def render(conn):
    today = datetime.now(SHANGHAI).date()
    lines = [
        "# A 股事件投研工作台 · 调度、告警和备份设计", "",
        f"第 10 课 · {today} · Apache Airflow 3.4.0 · Asia/Shanghai", "",
        "## 每日运行", "",
        " → ".join(LABELS.values()) + "。每班处理上海日期的前一天、当天和后一天。",
        ("每天 08:00 和 21:00 运行，周末照常。电脑恢复后自动追赶当天及前两个自然日，"
        "更早的日期在调度页手工补跑。08:00 开始到 09:15 有 75 分钟。"),
        ("目录按公告编号去重，原件按 SHA-256 存放。实时抽取使用评测实验室的批量运行器，"
        "按公告日、提示词、字典和路由续跑。归档课堂按固定输入复查行数和内容摘要。"), "",
        "## 失败与告警", "",
        ("第一次失败后按 5、10、20 分钟再试。第三次重试仍失败，登记公共告警，"
        "网页顶部显示红条，宿主机通知器向 Mac 发通知。恢复来源后按原业务日补跑。"),
        ("早班收尾仍有来源计数差额时按日期和板块告警。晚班记录差额。"
        "开发快演的重试等待单位为秒，实际用时还包括调度排队与任务启动。"), "",
        "## 备份与恢复", "",
        ("仅在本课用 pg_dump 做一次数据库快照，正式备份在 Lexar 的 backup 目录。"
        "先恢复到独立演练库，再删演练库，从同一份快照重建，逐表核对完整内容。"
        "演练结束清理备份和演练库。目录和原件可重新采集，人工金标、反馈和历史预测账本难以重建。"),
        ("恢复用时从删除演练库起计，到第二次恢复并核对表和编号序列结束。"
        "丢失行数按快照内容逐条核对，快照之后发生的写入另计。"), "",
        "## 本次实测", "",
    ]
    for point in effects.read(stage="scheduling", lesson=10, history=1, conn=conn):
        v = point["latest"]
        lines.append(f"- {point['metric']}：{v['value']}{v['unit']}。{v['note'] or ''}"
                     f"（登记于 {v['recorded_at'].astimezone(SHANGHAI):%Y-%m-%d %H:%M:%S}）")
    recent = conn.execute("""
        SELECT DISTINCT ON (step) step, result, recorded_at FROM scheduling_history
        WHERE state='success' AND step IN ('idempotency','backup','restore-drill','backup-clean')
        ORDER BY step,id DESC
    """).fetchall()
    values = {r["step"]: r["result"] for r in recent}
    item = values.get("idempotency")
    if item:
        lines += ["", f"同日连跑两遍 · {item['day']} · {item['mode']}", "",
                  "| 核对项 | 第一遍 | 第二遍 | 内容摘要 |", "|---|---:|---:|---|"]
        for t in item["tables"]:
            verdict = "相同" if t["matched"] else "有差异"
            if not t.get("included", True):
                verdict = "两遍均空，未计入比例"
            lines.append(f"| {t['name']} | {t['first']['count']} | {t['second']['count']} | {verdict} |")
    restored = values.get("restore-drill")
    if restored:
        lines += ["", f"恢复的备份 {restored['bytes']:,} 字节，演练编号 {restored['backup_id']}。", "",
                  "| 表 | 备份时 | 恢复后 | 行内容 |", "|---|---:|---:|---|"]
        for name, t in sorted(restored["tables"].items()):
            lines.append(f"| {name} | {t['before']} | {t['after']} | {'一致' if t['identical'] else '有差异'} |")
        if "sequences_checked" in restored:
            lines.append(f"\n两次恢复共核对 {restored['sequences_checked']} 个编号序列，"
                         f"{len(restored['sequence_mismatches'])} 个有差异。")
    cleaned = values.get("backup-clean")
    if cleaned and restored and cleaned["backup_id"] == restored["backup_id"]:
        lines.append(f"\n本次备份清理于 {cleaned['cleaned_at']}。")
    timings = conn.execute("""
        SELECT h.run_id,h.day,min(h.recorded_at) AS started,a.created_at AS fired
        FROM scheduling_history h JOIN alerts a ON a.dedup_key='scheduling:' || h.run_id || ':catalog'
        WHERE h.mode='outage' AND h.step='catalog' AND h.state='running' AND a.source='scheduling'
        GROUP BY h.run_id,h.day,a.created_at ORDER BY fired DESC LIMIT 1
    """).fetchone()
    if timings:
        delay = (timings["fired"] - timings["started"]).total_seconds()
        lines.append(f"\n断网演练 · {timings['day']}：从首次执行到最终告警 {delay:.1f} 秒。"
                     f"运行编号 {timings['run_id']}。")
    else:
        lines.append("\n断网到告警用时待实测。")
    return "\n".join(lines) + "\n"
