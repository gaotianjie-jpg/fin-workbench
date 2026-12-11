// 页内标签读配置：web/config/<组>/ 下每个 JSON 文件是一组标签，一个工作流放一个文件，互不冲突。
//   web/config/ledger-tabs/01-gateway-extract.json: [{ "href": "/ledger/gateway", "label": "网关", "order": 30 }]
import { readdir, readFile } from "node:fs/promises";
import path from "node:path";

export async function tabItems(group) {
  const folder = path.join(process.cwd(), "config", group);
  const merged = new Map();
  let files = [];
  try {
    files = (await readdir(folder)).filter(name => name.endsWith(".json")).sort();
  } catch {
    return [];
  }
  for (const name of files) {
    try {
      for (const item of JSON.parse(await readFile(path.join(folder, name), "utf8"))) {
        if (typeof item?.href === "string" && typeof item?.label === "string") {
          merged.set(item.href, { href: item.href, label: item.label, order: Number(item.order) || 0 });
        }
      }
    } catch {
      // 写坏的配置文件跳过。
    }
  }
  return [...merged.values()].sort((a, b) => a.order - b.order || a.href.localeCompare(b.href));
}
