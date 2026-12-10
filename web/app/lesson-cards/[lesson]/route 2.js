import { lessonCard } from "../../../lib/lessons";

export const dynamic = "force-dynamic";

export async function GET(request, { params }) {
  const { lesson } = await params;
  const card = await lessonCard(lesson);
  return card ? Response.json(card) : Response.json({ detail: "这一课还没有提示卡" }, { status: 404 });
}
