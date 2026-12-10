"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { Button, Card, ErrorNote, Tag } from "../../../components/ui";
import { api } from "../../../lib/client";
import { formatTime } from "../../../lib/format";

const LEVELS = [["fatal", "致命"], ["serious", "严重"], ["minor", "一般"], ["ignore", "不计"]];

// 错误分级清单：每种错定一个级别，写一句为什么。保存一次就是一个新版本，成绩单按最新一版数各级错误条数。
export default function Editor({ initial }) {
  const router = useRouter();
  const [list, setList] = useState(initial);
  const [items, setItems] = useState(() => initial.items.map(item => ({ ...item, note: item.note || "" })));
  const [state, setState] = useState({ busy: false, error: "", saved: false });
  const dirty = items.some((item, index) => item.level !== list.items[index].level || item.note !== (list.items[index].note || ""));
  const count = level => items.filter(item => item.level === level).length;

  function change(key, patch) {
    setItems(current => current.map(item => item.key === key ? { ...item, ...patch } : item));
    setState(current => ({ ...current, saved: false }));
  }

  async function save() {
    setState({ busy: true, error: "", saved: false });
    try {
      const saved = await api("/evals/levels", { method: "POST", body: { items: items.map(({ key, level, note }) => ({ key, level, note })) } });
      setList(saved);
      setItems(saved.items.map(item => ({ ...item, note: item.note || "" })));
      setState({ busy: false, error: "", saved: true });
      router.refresh();
    } catch (failure) {
      setState({ busy: false, error: failure.message, saved: false });
    }
  }

  return <Card title={list.version ? `第 ${list.version} 版（${formatTime(list.saved_at)} 存的）` : "还没定过，下面是建议稿"}
    note={`现在：致命 ${count("fatal")} 种，严重 ${count("serious")} 种，一般 ${count("minor")} 种，不计 ${count("ignore")} 种。加权错误分按致命 10、严重 3、一般 1 计，折到每 100 份公告。`}
    actions={<Button variant="primary" disabled={state.busy || (!dirty && list.version > 0)} onClick={save}>
      {list.version ? "存成新版本" : "按这份定下来"}</Button>}>
    {state.error && <ErrorNote>{state.error}</ErrorNote>}
    {state.saved && <div className="ok-note">已保存。之后出的成绩单按这一版数各级错误；以前的成绩单不变。</div>}
    <div className="scroll"><table className="data-table">
      <thead><tr><th>哪种错</th><th style={{ width: "15rem" }}>你定的级别</th><th>为什么这么定（可不填）</th></tr></thead>
      <tbody>{items.map(item => <tr key={item.key}>
        <td><strong>{item.label}</strong>{!item.auto && <> <Tag tone="info">程序数不出来</Tag></>}
          <small>{item.explain}　建议：{LEVELS.find(([key]) => key === item.default)[1]}</small></td>
        <td><span className="level-pick" role="group" aria-label={`${item.label}的级别`}>
          {LEVELS.map(([key, label]) => <button type="button" key={key} aria-pressed={item.level === key}
            className={item.level === key ? `on ${key}` : ""} onClick={() => change(item.key, { level: key })}>{label}</button>)}
        </span></td>
        <td><input type="text" value={item.note} style={{ width: "100%" }} placeholder="例如：下游算完成率会直接算错"
          onChange={event => change(item.key, { note: event.target.value })} /></td>
      </tr>)}</tbody>
    </table></div>
  </Card>;
}
