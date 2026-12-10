// 把 pdfjs-dist 自带的解析线程、字符映射表和标准字体从 node_modules 里端出来给浏览器。
// 中文公告常用预定义的字符映射（CMap），缺了它整页会是空白或乱码。
import { readFile } from "node:fs/promises";
import path from "node:path";

const root = path.join(process.cwd(), "node_modules", "pdfjs-dist");
const FOLDERS = new Set(["build", "cmaps", "standard_fonts", "wasm", "iccs"]);
const TYPES = { ".mjs": "text/javascript", ".wasm": "application/wasm" };

export async function GET(request, { params }) {
  const { file } = await params;
  const safe = file.length >= 2 && FOLDERS.has(file[0])
    && file.every(part => /^[A-Za-z0-9][A-Za-z0-9._-]*$/.test(part));
  if (!safe) return new Response("not found", { status: 404 });
  try {
    const body = await readFile(path.join(root, ...file));
    return new Response(body, { headers: {
      "Content-Type": TYPES[path.extname(file.at(-1))] || "application/octet-stream",
      "Cache-Control": "public, max-age=86400",
    } });
  } catch {
    return new Response("not found", { status: 404 });
  }
}
