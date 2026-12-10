// 导航读配置：web/config/nav/ 下每个 JSON 文件是一组页面，一个工作流放一个文件，互不冲突。
//   [{ "href": "/events", "label": "事件雷达和原件核验", "order": 20 }]
// order 小的排前面；同一个 href 出现多次时，文件名靠后的覆盖靠前的。
import { readdir, readFile } from "node:fs/promises";
import path from "node:path";

const folder = path.join(process.cwd(), "config", "nav");

export async function navItems() {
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
      // 写坏的配置文件跳过，不让整站导航消失。
    }
  }
  return [...merged.values()].sort((a, b) => a.order - b.order || a.href.localeCompare(b.href));
}
