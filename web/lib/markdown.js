// 够用的 Markdown 解析：标题、段落、有序和无序列表、引用块、代码块、分隔线，
// 行内支持加粗、行内代码和链接。输出一棵小树，由 components/ui/Markdown.js 渲染成元素，
// 全程不拼 HTML 字符串，所以提示卡里写什么都不会变成可执行的标签。

const SAFE_LINK = /^(https?:\/\/|\/(?!\/)|#|mailto:)/i;

export function parseInline(text) {
  const nodes = [];
  const pattern = /\*\*([^*]+)\*\*|`([^`]+)`|\[([^\]]+)\]\(([^)\s]+)\)/g;
  let last = 0;
  for (const match of text.matchAll(pattern)) {
    if (match.index > last) nodes.push({ type: "text", text: text.slice(last, match.index) });
    if (match[1] !== undefined) nodes.push({ type: "strong", children: parseInline(match[1]) });
    else if (match[2] !== undefined) nodes.push({ type: "code", text: match[2] });
    else if (SAFE_LINK.test(match[4])) nodes.push({ type: "link", href: match[4], children: parseInline(match[3]) });
    else nodes.push({ type: "text", text: match[3] });
    last = match.index + match[0].length;
  }
  if (last < text.length) nodes.push({ type: "text", text: text.slice(last) });
  return nodes;
}

const BULLET = /^\s*[-*+]\s+(.*)$/;
const NUMBER = /^\s*\d+[.)]\s+(.*)$/;
const HEADING = /^(#{1,4})\s+(.*?)\s*#*$/;
const QUOTE = /^\s*>\s?(.*)$/;

export function parseMarkdown(source) {
  const lines = String(source ?? "").replace(/\r\n?/g, "\n").split("\n");
  const blocks = [];
  let index = 0;
  const startsBlock = line => HEADING.test(line) || BULLET.test(line) || NUMBER.test(line)
    || QUOTE.test(line) || line.startsWith("```") || /^\s*(---+|\*\*\*+)\s*$/.test(line);
  while (index < lines.length) {
    const line = lines[index];
    if (!line.trim()) { index += 1; continue; }
    if (line.startsWith("```")) {
      const body = [];
      index += 1;
      while (index < lines.length && !lines[index].startsWith("```")) body.push(lines[index++]);
      index += 1;
      blocks.push({ type: "pre", text: body.join("\n") });
      continue;
    }
    if (/^\s*(---+|\*\*\*+)\s*$/.test(line)) { blocks.push({ type: "hr" }); index += 1; continue; }
    const heading = line.match(HEADING);
    if (heading) {
      blocks.push({ type: "heading", level: heading[1].length, children: parseInline(heading[2]) });
      index += 1;
      continue;
    }
    if (QUOTE.test(line)) {
      const body = [];
      while (index < lines.length && QUOTE.test(lines[index])) body.push(lines[index++].match(QUOTE)[1]);
      blocks.push({ type: "quote", children: parseMarkdown(body.join("\n")) });
      continue;
    }
    if (BULLET.test(line) || NUMBER.test(line)) {
      const marker = BULLET.test(line) ? BULLET : NUMBER;
      const items = [];
      while (index < lines.length && marker.test(lines[index])) {
        let text = lines[index++].match(marker)[1];
        // 缩进的续行并进上一条。
        while (index < lines.length && /^\s{2,}\S/.test(lines[index]) && !startsBlock(lines[index])) {
          text += " " + lines[index++].trim();
        }
        items.push(parseInline(text));
      }
      blocks.push({ type: "list", ordered: marker === NUMBER, items });
      continue;
    }
    const body = [];
    while (index < lines.length && lines[index].trim() && !startsBlock(lines[index])) body.push(lines[index++].trim());
    blocks.push({ type: "paragraph", children: parseInline(body.join(" ")) });
  }
  return blocks;
}
