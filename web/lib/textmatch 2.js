// 在 PDF 一页的文字块里找一句原句，给原件阅读器画黄框用。
// 后端核对用的是 pdfplumber 抽的文字，浏览器里是 pdf.js 抽的，两边在空格和换行上不一致，
// 原句还可能跨行。所以两边都先去掉空白和版面符号再比，和后端的对齐步骤是同一个口径。

// 空白、零宽字符，以及符号字体留下的私用区字符（版面上的项目符号）。
const IGNORABLE = /[\s\u200b-\u200d\ufeff\ue000-\uf8ff]/;

export function squeeze(text) {
  let out = "";
  for (const char of String(text ?? "")) if (!IGNORABLE.test(char)) out += char;
  return out;
}

// items 是一页里按阅读顺序排的文字块（字符串）。找到时返回每个相关文字块里被命中的
// 字符区间 [{ item, start, end }]（end 不含）；找不到返回 null。
export function findQuote(items, quote) {
  const target = squeeze(quote);
  if (!target) return null;
  let flat = "";
  const owner = [];
  items.forEach((text, item) => {
    Array.from(String(text ?? "")).forEach((char, offset) => {
      if (IGNORABLE.test(char)) return;
      flat += char;
      // 一个字符可能占两个 UTF-16 单元，按单元记，和 flat 的下标对齐。
      for (let unit = 0; unit < char.length; unit += 1) owner.push({ item, offset });
    });
  });
  const at = flat.indexOf(target);
  if (at === -1) return null;
  const ranges = [];
  for (let index = at; index < at + target.length; index += 1) {
    const { item, offset } = owner[index];
    const last = ranges.at(-1);
    if (last && last.item === item) last.end = offset + 1;
    else ranges.push({ item, start: offset, end: offset + 1 });
  }
  return ranges;
}

// 估一段文字在行里占的宽度比例：中日韩等全角字符算 2，其余算 1。
export function visualWidth(text) {
  let width = 0;
  for (const char of String(text ?? "")) width += /[\u2e80-\uffef]/.test(char) ? 2 : 1;
  return width;
}
