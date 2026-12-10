import { ErrorNote, PageHeader } from "../../../components/ui";
import { readBackend, readBackendOr } from "../../../lib/server";
import Gateway from "./Gateway";

export default async function Page() {
  let keys;
  try {
    keys = await readBackend("/gateway/keys", { timeout: 12000 });
  } catch (error) {
    return <><PageHeader title="网关" /><ErrorNote>{error.message}</ErrorNote></>;
  }
  const [changes, config] = await Promise.all([
    readBackendOr("/gateway/changes?limit=10", { items: [] }), readBackendOr("/lab/config", { routes: [] }),
  ]);
  return <>
    <PageHeader title="网关" note="所有大模型调用都从网关出去。每个应用一把虚拟密钥，各自有花费上限和每分钟次数；百炼的真密钥只放在网关里。" />
    <Gateway initial={keys} initialChanges={changes.items} routes={config.routes} />
  </>;
}
