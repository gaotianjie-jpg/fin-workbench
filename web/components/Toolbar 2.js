"use client";

import { useState } from "react";
import { setCookie } from "../lib/client";
import { AS_OF_COOKIE, replayLabel, ROLE_COOKIE, ROLES, validDate } from "../lib/roles";

// 顶栏：岗位、回放日期、今日花费、版本号。岗位和日期写进 cookie 后刷新当前页，
// 服务端取数和 /api 转发都会带上它们。
export default function Toolbar({ spend, version, role, asOf }) {
  const [pending, setPending] = useState(false);
  const today = new Date(Date.now() + 8 * 3600 * 1000).toISOString().slice(0, 10);

  function apply(name, value) {
    setPending(true);
    setCookie(name, value);
    window.location.reload();
  }

  return <>
    <header className="toolbar">
      <a className="brand" href="/">A 股事件投研工作台</a>
      <div className="controls">
        <label>岗位 <select value={role} disabled={pending} onChange={event => apply(ROLE_COOKIE, event.target.value)}>
          {ROLES.map(item => <option key={item.code} value={item.code}>{item.name}</option>)}</select></label>
        <label>历史时点 <input type="date" aria-label="历史时点回放" value={asOf} max={today} disabled={pending}
          onChange={event => apply(AS_OF_COOKIE, validDate(event.target.value))} /></label>
        {asOf && <button type="button" className="back-to-now" disabled={pending} onClick={() => apply(AS_OF_COOKIE, "")}>回到现在</button>}
        <span>今日花费 <b>{spend}</b></span>
        <span className="version">{version}</span>
      </div>
    </header>
    {asOf && <div className="replay-banner" role="status">
      <strong>正在回放：</strong>只显示 {replayLabel(asOf)}收盘时能知道的信息
      <button type="button" disabled={pending} onClick={() => apply(AS_OF_COOKIE, "")}>回到现在</button>
    </div>}
  </>;
}
