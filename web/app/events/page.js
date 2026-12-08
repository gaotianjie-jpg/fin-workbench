import Link from "next/link";
import { readBackend } from "../../lib/server";

const size = 30;
const time = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai", dateStyle: "short", timeStyle: "medium", hour12: false,
});

const date = new Intl.DateTimeFormat("zh-CN", { timeZone: "Asia/Shanghai", dateStyle: "short" });

export default async function Events({ searchParams }) {
  const params = await searchParams;
  const number = Number(params.page);
  const page = Number.isSafeInteger(number) && number > 0 && number < 10000000 ? number : 1;
  let rows;
  let more = false;
  try {
    const result = await readBackend(`/announcements?limit=${size}&offset=${(page - 1) * size}`);
    if (Array.isArray(result.items)) {
      rows = result.items;
      more = result.has_more === true;
    }
  } catch {
    // 单独显示读取失败，避免把故障显示成空目录。
  }
  return <section><h1>事件雷达和原件核验</h1>
    {rows == null ? <p role="alert">公告目录暂不可读，请检查后端和数据库。</p> :
      rows.length === 0 ? <p>本页暂无公告。</p> :
      <div className="scroll"><table><thead><tr>
        <th>挂网时间（上海）</th><th>证券</th><th>公告标题 / 官方原件</th><th>主题</th>
      </tr></thead><tbody>{rows.map(item =>
        <tr key={item.announcement_id}>
          <td>{item.announcement_time_known === false
            ? <>{date.format(new Date(item.published_at))}<small>挂网时刻未知</small></>
            : time.format(new Date(item.published_at))}</td>
          <td>{item.security_name}<small>{item.security_code}</small>
            {item.code_needs_review && <small>代码待核实</small>}</td>
          <td><a href={item.official_url} target="_blank" rel="noreferrer">{item.title}</a></td>
          <td>{item.topic === "share_buyback" ? "回购" : "其他"}</td>
        </tr>
      )}</tbody></table></div>}
    <div className="pager">
      {page > 1 && <Link href={`/events?page=${page - 1}`}>上一页</Link>}
      {more && <Link href={`/events?page=${page + 1}`}>下一页</Link>}
    </div>
  </section>;
}
