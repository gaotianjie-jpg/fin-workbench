"use client";

import { Field } from "../../../components/ui";

// 选"测哪一版"：提示词版本、路由、开不开思考。value: { prompt_version, route, thinking }。
export function TargetPicker({ options, value, onChange, disabled, showThinking = true }) {
  const set = change => onChange({ ...value, ...change });
  return <>
    <Field label="提示词版本"><select value={value.prompt_version} disabled={disabled} onChange={event => set({ prompt_version: event.target.value })}>
      {options.prompt_versions.map(item => <option key={item.version} value={item.version}>{item.version}{item.source === "file" ? "（备课参考版）" : ""}</option>)}
    </select></Field>
    <Field label="模型路由"><select value={value.route} disabled={disabled} onChange={event => set({ route: event.target.value })}>
      {options.routes.map(item => <option key={item.route} value={item.route}>{item.label}</option>)}
    </select></Field>
    {showThinking && <Field label="思考"><select value={value.thinking ? "1" : "0"} disabled={disabled} onChange={event => set({ thinking: event.target.value === "1" })}>
      <option value="0">关（缺省）</option><option value="1">开</option></select></Field>}
  </>;
}

// 下拉框的初始值：有 v1 就选 v1（学员第 2 课写的），否则选第一个。
export function defaultTarget(options, preferred = "v1") {
  const versions = options.prompt_versions.map(item => item.version);
  return { prompt_version: versions.includes(preferred) ? preferred : versions[0] || "ref", route: "buyback", thinking: false };
}
