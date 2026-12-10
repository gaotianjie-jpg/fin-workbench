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
// 区间 [{ item, start, end }]（end 不含）；找不到返回 null。
// start、end 一律是 UTF-16 下标，可以直接交给 String.prototype.slice：
// 辅助平面的汉字（如 𠮷）占两个单元，按字符数算会整体错位。
export function findQuote(items, quote) {
  const target = squeeze(quote);
  if (!target) return null;
  const { flat, owner } = flatten(items, IGNORABLE);
  const at = flat.indexOf(target);
  return at === -1 ? null : rangesAt(owner, at, target.length);
}

// 精确位置以 /pages 的 pdfplumber 页文字为准。PDF.js 分块和空白可以不同，
// 其余字符或阅读顺序不同就不能将后端位置安全地映射到画布。
export function positionedQuote(items, page, evidence) {
  const { quote_start: qs, quote_end: qe, value_start: vs, value_end: ve } = evidence;
  if (typeof page !== "string" || ![qs, qe, vs, ve].every(Number.isSafeInteger)
      || qs < 0 || qs > vs || vs >= ve || ve > qe || qe > page.length
      || page.slice(qs, qe) !== evidence.quote || page.slice(vs, ve) !== evidence.value) return null;
  const { flat, owner } = flatten(items, /\s/u);
  const compact = text => text.replace(/\s/gu, "");
  if (compact(page) !== flat) return null;
  const length = compact(evidence.quote).length;
  return length ? rangesAt(owner, compact(page.slice(0, qs)).length, length) : null;
}

function flatten(items, ignorable) {
  let flat = "";
  const owner = [];  // flat 的每个 UTF-16 单元来自哪个文字块、那个字符在块里的起止下标
  items.forEach((raw, item) => {
    const text = String(raw ?? "");
    let offset = 0;
    for (const char of text) {
      const start = offset;
      offset += char.length;
      if (ignorable.test(char)) continue;
      flat += char;
      for (let unit = 0; unit < char.length; unit += 1) owner.push({ item, start, end: offset });
    }
  });
  return { flat, owner };
}

function rangesAt(owner, at, length) {
  const ranges = [];
  for (let index = at; index < at + length; index += 1) {
    const { item, start, end } = owner[index];
    const last = ranges.at(-1);
    if (last && last.item === item) last.end = end;
    else ranges.push({ item, start, end });
  }
  return ranges;
}

// 估一段文字在行里占的宽度比例：中日韩等全角字符算 2，其余算 1。
export function visualWidth(text) {
  let width = 0;
  for (const char of String(text ?? "")) width += /[\u2e80-\uffef]/.test(char) ? 2 : 1;
  return width;
}
