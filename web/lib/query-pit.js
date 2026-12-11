// 续做时重新向后端读取题目和结果。浏览器只存练习编号。
export function runKey(role, asOf) {
  return `lesson-07:${role}:${asOf || "now"}`;
}

export const cardLabels = { sample: "样本范围", cutoff: "截至时点", dedup: "去重方法", nulls: "空值处理" };

export function quizProgress(items, turns) {
  const latest = new Map();
  for (const turn of turns) {
    if (!latest.has(turn.quiz_no) || turn.attempt > latest.get(turn.quiz_no).attempt) {
      latest.set(turn.quiz_no, turn);
    }
  }
  const pending = items.find(item => latest.get(item.no)?.decision?.decision !== "confirm");
  return { next: pending || null, turn: pending ? latest.get(pending.no) : null };
}

export function rulesMarkdown({ version, confirmed_at, rules }) {
  return [
    "# 时点规则卡", "", `版本　${version}`, `确认时刻　${confirmed_at}`, "",
    ...rules.map(rule => `- ${rule}`), "",
  ].join("\n");
}

export function saveText(filename, value) {
  const url = URL.createObjectURL(new Blob([value], { type: "text/markdown;charset=utf-8" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 5000);
}

// 同一列才放在一张图里。缺数保留空缺，条形的长度按绝对值缩放。
export function resultBars(rows) {
  const keys = Object.keys(rows[0] || {});
  const numeric = value => (typeof value === "number" || (typeof value === "string" && /^-?\d+(\.\d+)?$/.test(value))) && Number.isFinite(Number(value));
  const key = keys.includes("answer") ? "answer" : keys.find(k => !["missing", "missing_dates", "group_name"].includes(k) && rows.some(row => numeric(row[k])));
  if (!key) return [];
  const values = rows.filter(row => numeric(row[key]));
  const max = Math.max(1, ...values.map(row => Math.abs(Number(row[key]))));
  return values.slice(0, 20).map((row, index) => ({
    label: row.group_name ?? (rows.length === 1 ? "答案" : `第 ${index + 1} 行`),
    value: row[key], width: Math.abs(Number(row[key])) / max * 100,
  }));
}
