import { parseMarkdown } from "../../lib/markdown";

function inline(nodes) {
  return nodes.map((node, index) => {
    if (node.type === "strong") return <strong key={index}>{inline(node.children)}</strong>;
    if (node.type === "code") return <code key={index}>{node.text}</code>;
    if (node.type === "link") {
      const outside = /^https?:/i.test(node.href);
      return <a key={index} href={node.href} target={outside ? "_blank" : undefined}
        rel={outside ? "noreferrer" : undefined}>{inline(node.children)}</a>;
    }
    return node.text;
  });
}

function block(node, index) {
  if (node.type === "heading") {
    const Level = `h${Math.min(node.level + 1, 5)}`;
    return <Level key={index}>{inline(node.children)}</Level>;
  }
  if (node.type === "list") {
    const List = node.ordered ? "ol" : "ul";
    return <List key={index}>{node.items.map((item, at) => <li key={at}>{inline(item)}</li>)}</List>;
  }
  if (node.type === "quote") return <blockquote key={index}>{node.children.map(block)}</blockquote>;
  if (node.type === "pre") return <pre key={index}>{node.text}</pre>;
  if (node.type === "hr") return <hr key={index} />;
  return <p key={index}>{inline(node.children)}</p>;
}

// 把 Markdown 文字渲染成元素。支持的写法见 lib/markdown.js。
export function Markdown({ source }) {
  return <div className="markdown">{parseMarkdown(source).map(block)}</div>;
}
