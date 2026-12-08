import { serviceHealth } from "../lib/server";

export default async function Home() {
  const services = await serviceHealth();
  return <section>
    <h1>服务健康状态</h1>
    <ul className="services">{services.map(({ name, ok }) =>
      <li key={name}><span>{name}</span><strong className={ok ? "ok" : "bad"}>{ok ? "正常" : "探测失败"}</strong></li>
    )}</ul>
    <a href="/">刷新状态</a>
  </section>;
}
