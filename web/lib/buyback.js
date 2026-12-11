// 回购八个字段在网页上的叫法和写法，事件雷达、核验页、字典页、抽查页共用。
export const FIELDS = [
  ["first_plan_date", "首次预案日"], ["stage", "阶段"], ["purpose", "用途"], ["funding_source", "资金来源"],
  ["amount_lower", "金额下限（元）"], ["amount_upper", "金额上限（元）"], ["price_cap", "价格上限（元/股）"],
  ["repurchased_amount", "已回购金额（元）"],
];
export const MONEY = new Set(["amount_lower", "amount_upper", "price_cap", "repurchased_amount"]);
export const CHOICE_FIELDS = ["stage", "purpose", "funding_source"];
const KIND_LABELS = { date: "日期，抄原文", money: "金额，抄原文的数字和单位，程序换算成元", price: "价格，抄原文，程序换算成元/股", text: "抄原文用词", choice: "固定选项" };

// 金额（元）写成人看的样子：满一亿用亿元，满一万用万元。
export function formatYuan(value) {
  if (value == null || value === "" || !Number.isFinite(Number(value))) return "—";
  const amount = Number(value);
  const show = (number, unit) => number.toLocaleString("zh-CN", { maximumFractionDigits: 2 }) + unit;
  if (Math.abs(amount) >= 1e8) return show(amount / 1e8, " 亿元");
  if (Math.abs(amount) >= 1e4) return show(amount / 1e4, " 万元");
  return show(amount, " 元");
}

export function amountRange(lower, upper) {
  if (lower == null && upper == null) return "—";
  if (lower == null) return `不超过 ${formatYuan(upper)}`;
  if (upper == null) return `不低于 ${formatYuan(lower)}`;
  return `${formatYuan(lower)} ～ ${formatYuan(upper)}`;
}

// 把一格的证据变成原件阅读器的定位目标。金额和日期的证据自带原句和值的位置；
// 选项字段只有原句的位置（选项名不在原文里），整句都算要标出的部分。
// 没有位置的旧证据退回按原句文字去找。没有页码返回 null。
export function evidenceTarget(evidence) {
  if (!evidence || typeof evidence !== "object" || !Number.isInteger(evidence.page)) return null;
  const quote = typeof evidence.quote === "string" ? evidence.quote : "";
  const { quote_start: qs, quote_end: qe, value_start: vs, value_end: ve } = evidence;
  if (!Number.isSafeInteger(qs) || !Number.isSafeInteger(qe)) return { page: evidence.page, quote };
  if (Number.isSafeInteger(vs) && Number.isSafeInteger(ve) && typeof evidence.value === "string") {
    return { page: evidence.page, quote, value: evidence.value, quote_start: qs, quote_end: qe, value_start: vs, value_end: ve };
  }
  return { page: evidence.page, quote, value: quote, quote_start: qs, quote_end: qe, value_start: qs, value_end: qe };
}

export const kindLabel = field => KIND_LABELS[field?.kind] || "抄原文用词";

// 字典是不是和另一版一模一样（比定义、类型、选项、单多选）。
export function sameSpec(a, b) {
  const pick = spec => JSON.stringify(Object.entries(spec?.fields || {}).map(([name, field]) =>
    [name, field.kind, field.definition || "", field.kind === "choice" ? field.options : null, field.kind === "choice" ? !!field.multiple : null]));
  return pick(a) === pick(b);
}

// 浏览器里先查一遍，出错的话给一句人话；没问题返回空串。后端还会再查。
export function specProblem(spec) {
  for (const name of CHOICE_FIELDS) {
    const field = spec.fields[name];
    if (field.kind !== "choice") continue;
    const options = field.options.map(option => option.trim());
    if (options.some(option => !option)) return `${field.label}有空着的选项，填上或删掉`;
    if (options.some(option => /[;；]/.test(option))) return `${field.label}的选项里不能带分号`;
    if (new Set(options).size !== options.length) return `${field.label}的选项有重复`;
    if (options.length < 2) return `${field.label}至少要两个选项`;
  }
  return "";
}

// 导出这一课要交的"字段字典"。
export function dictionaryMarkdown({ version, spec, date, note }) {
  const lines = [`# 回购公告字段字典 ${version}`, "", `版本：${version}　日期：${date}　负责人：【课上填：姓名】`, ""];
  if (note) lines.push(`这一版改了什么：${note}`, "");
  lines.push("适用范围：沪深北 A 股标题含“回购”的公告。", "", "通用规则：", "",
    "1. 原文写了的字段填值、页码、原句三样；原文没写的整格为空，不填 0、不填“无”。",
    "2. 金额、价格、日期的值必须逐字出现在原句里；固定选项字段的值必须在选项清单里。原句都必须逐字出现在所填页码那一页。",
    "3. 金额、价格只抄原文数字和单位，由程序换算：金额存元，价格存元/股。",
    "4. 任何一格核对不通过，这份公告本次抽取不入库，记录出错字段和原因。",
    "5. 同一轮回购按“证券代码 + 首次预案日”串联；更正、调整追加新行，不覆盖旧行。", "",
    "| 字段名 | 中文名 | 类型 | 定义 | 取值 | 原文没写时 |", "|---|---|---|---|---|---|");
  for (const [name, field] of Object.entries(spec.fields)) {
    const values = field.kind === "choice" ? `${field.multiple ? "可多选" : "单选"}：${field.options.join("、")}` : kindLabel(field);
    lines.push(`| ${name} | ${field.label} | ${field.kind === "choice" ? "固定选项" : field.kind === "text" ? "文本" : field.kind === "date" ? "日期" : "金额"} | ${(field.definition || "【课上填】").replaceAll("|", "\\|").replaceAll("\n", " ")} | ${values} | 空 |`);
  }
  lines.push("", "不由模型抽取、由程序判定的：公告日期和可用时间（取自公告目录）。", "", "本版定下的决定：【课上填】。");
  return lines.join("\n") + "\n";
}

// 提示词四块拼成一整段。blocks: { role, rules, example1, example2, format }
export function assemblePrompt(blocks) {
  const parts = [["角色", blocks.role], ["规矩", blocks.rules],
    ["边界反例", [blocks.example1 && `反例一：${blocks.example1.trim()}`, blocks.example2 && `反例二：${blocks.example2.trim()}`].filter(Boolean).join("\n\n")],
    ["输出格式", blocks.format]];
  return parts.filter(([, text]) => text && text.trim()).map(([title, text]) => `# ${title}\n\n${text.trim()}`).join("\n\n") + "\n";
}

// 按字典给"规矩"一块起个底稿：每个字段一条，选项字段写明只能从选项里选。
export function rulesDraft(spec) {
  const lines = ["1. 原文写了的字段填 value（字段值）、page（页码，整数）、quote（原句，从那一页原样照抄，一个字、一个空格都不改）；原文没写的字段整格填 null，不猜、不填 0、不填“无”。",
    "2. 金额和价格照抄原文的数字和单位（元、万元、亿元），不换算、不带“人民币”；日期照抄原文写法。这几格的 value 必须逐字出现在 quote 里。"];
  let number = 3;
  for (const [name, field] of Object.entries(spec.fields)) {
    const choice = field.kind === "choice" ? `只能从用户消息给的选项里选${field.multiple ? "，可以多选，value 写成数组" : "一个"}，选项一个字不改；quote 抄能说明为什么这样选的原句。` : "";
    lines.push(`${number}. ${name}（${field.label}）：${field.definition || ""}${choice}`);
    number += 1;
  }
  return lines.join("\n");
}

export const FORMAT_DRAFT = "只输出一个 JSON 对象，键正好是用户消息里“输出字段”的那几个，不多不少。不要输出解释文字，不要加 Markdown 代码块标记。每个键的值要么是 null，要么是 {\"value\": …, \"page\": 页码, \"quote\": \"原句\"}。";
