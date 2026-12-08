"use client";

import { useEffect, useState } from "react";

const roles = ["研究员", "投行", "合规", "产品负责人"];

export default function Toolbar({ spend, version }) {
  const [role, setRole] = useState(roles[0]);
  useEffect(() => {
    const stored = window.sessionStorage.getItem("workbench-role");
    if (roles.includes(stored)) setRole(stored);
  }, []);

  function changeRole(event) {
    setRole(event.target.value);
    window.sessionStorage.setItem("workbench-role", event.target.value);
  }

  return (
    <header className="toolbar">
      <a className="brand" href="/">A 股事件投研工作台</a>
      <div className="controls">
        <label>岗位 <select value={role} onChange={changeRole}>{roles.map(x => <option key={x}>{x}</option>)}</select></label>
        <label title="第 8 课上线">历史时点 <input aria-label="历史时点回放，第 8 课上线" type="date" disabled /></label>
        <span>今日花费 <b>{spend}</b></span>
        <span className="version">{version}</span>
      </div>
    </header>
  );
}
