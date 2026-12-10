// 提示卡：web/content/lessons/NN.md，NN 是两位数的课次。
import { readdir, readFile } from "node:fs/promises";
import path from "node:path";

const folder = path.join(process.cwd(), "content", "lessons");

function titleOf(source, lesson) {
  const heading = source.split("\n").find(line => line.startsWith("# "));
  return heading ? heading.slice(2).trim() : `第 ${Number(lesson)} 课`;
}

export async function lessonList() {
  let files = [];
  try {
    files = (await readdir(folder)).filter(name => /^\d{2}\.md$/.test(name)).sort();
  } catch {
    return [];
  }
  return Promise.all(files.map(async name => {
    const lesson = name.slice(0, 2);
    return { lesson, title: titleOf(await readFile(path.join(folder, name), "utf8"), lesson) };
  }));
}

export async function lessonCard(lesson) {
  if (!/^\d{2}$/.test(lesson)) return null;
  try {
    const source = await readFile(path.join(folder, `${lesson}.md`), "utf8");
    return { lesson, title: titleOf(source, lesson), source };
  } catch {
    return null;
  }
}
