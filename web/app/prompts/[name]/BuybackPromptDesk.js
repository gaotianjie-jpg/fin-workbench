"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { Card, PromptEditor } from "../../../components/ui";
import { api } from "../../../lib/client";
import { assemblePrompt, FORMAT_DRAFT, rulesDraft } from "../../../lib/buyback";

const KEY = "wb_prompt_blocks_buyback_extract";
const EMPTY = { role: "", rules: "", example1: "", example2: "", format: "" };
const BLOCKS = [
  ["role", "一、角色", "一两句话说清它是谁、干什么、不干什么。写成“录入员”，别写成“分析师”：写成分析师它就会开始分析。", 3,
    "例：你是上市公司公告的数据录入员，从一份 A 股回购公告里把指定字段原样抄成一张表。你只抄原文，不推算，不补全，不解释。"],
  ["rules", "二、规矩", "把字段字典逐条写成它能照做的句子，每条一句、编号，不写“尽量”“一般”。可以点右边的按钮按字典起个底稿再改。", 12, ""],
  ["example1", "三、边界反例一", "挑程序核对拦不住的错，写出“原文是什么、错误的填法、正确的填法”。例子用虚构的公司和数字，不要抄真实公告。", 5,
    "例：原文只写“回购资金总额不超过人民币1亿元（含）”，没有写下限。错误：amount_lower 填“0元”，或把“1亿元”也填进去。正确：amount_lower 填 null。"],
  ["example2", "三、边界反例二", "第二条。", 5,
    "例：进展公告先写方案金额“不低于5,000万元且不超过10,000万元”，后写“累计支付的总金额为3,210.50万元”。错误：repurchased_amount 填“10,000万元”。正确：填“3,210.50万元”。"],
  ["format", "四、输出格式", "说清只输出一个 JSON 对象、键是哪几个、不要解释文字。这一块里必须出现“JSON”这个词。", 4, ""],
];

// 回购抽取提示词的写作台：上面按四块填，点一下拼成一整段放进下面的编辑器；保存时记下配的是哪版字典。
export default function BuybackPromptDesk({ dictionaries }) {
  const saved = dictionaries.versions.filter(item => item.source === "db");
  const [dictionary, setDictionary] = useState((saved[0] || dictionaries.versions[0]).version);
  const [blocks, setBlocks] = useState(EMPTY);
  const [incoming, setIncoming] = useState(null);
  const [notice, setNotice] = useState("");
  const [bindings, setBindings] = useState(dictionaries.bindings);
  const spec = dictionaries.versions.find(item => item.version === dictionary)?.spec;

  useEffect(() => {
    try { const stored = JSON.parse(window.localStorage.getItem(KEY) || "null"); if (stored) setBlocks({ ...EMPTY, ...stored }); } catch { /* 草稿坏了就从空的开始 */ }
  }, []);

  function patch(name, text) {
    const next = { ...blocks, [name]: text };
    setBlocks(next);
    window.localStorage.setItem(KEY, JSON.stringify(next));
  }

  const assembled = assemblePrompt(blocks);
  const filled = BLOCKS.filter(([name]) => blocks[name].trim()).length;
  const missingJson = filled > 0 && !/JSON/i.test(assembled);

  async function onSaved(version) {
    try {
      await api("/buyback/prompt-dictionary", { method: "POST", body: { prompt_version: version, dictionary_version: dictionary } });
      setBindings({ ...bindings, [version]: dictionary });
      setNotice(`提示词 ${version} 已保存，配的是字典 ${dictionary}。以后用 ${version} 抽取，就按字典 ${dictionary} 的选项核对。`);
    } catch (failure) {
      setNotice(`提示词 ${version} 已保存，但没记上配哪版字典：${failure.message}`);
    }
  }

  return <>
    <Card title="按四块写" note="四块写完点“拼成一整段”，下面的编辑区里就是最后发给模型的系统提示词。四块只是帮你想清楚，存下来的是一整段文字。"
      actions={<>
        <label>配哪版字典 <select value={dictionary} onChange={event => setDictionary(event.target.value)}>
          {dictionaries.versions.map(item => <option key={item.version} value={item.version}>{item.version}{item.source === "db" ? "" : "（系统自带）"}</option>)}</select></label>
        <Link className="button small ghost" href="/events/dictionary">改字典</Link></>}>
      {saved.length === 0 && <div className="error-note" role="status">你还没有保存过字段字典。先去“改字典”定好选项并保存，再回来写提示词。</div>}
      <p className="card-note">字典 {dictionary} 里固定选项的字段（{spec ? Object.values(spec.fields).filter(field => field.kind === "choice").map(field => field.label).join("、") || "没有" : "—"}）的选项清单，系统会随每次请求自动发给模型，并由程序核对；提示词里说清“只能从给定选项里选”就行，不用把选项再抄一遍。</p>
      {BLOCKS.map(([name, title, hint, rows, placeholder]) => <div key={name} className="guide-block">
        <label><b>{title}</b><span className="field-hint">{hint}</span>
          <textarea rows={rows} value={blocks[name]} placeholder={placeholder} onChange={event => patch(name, event.target.value)} spellCheck={false} /></label>
        {name === "rules" && spec && <button type="button" className="button small" onClick={() => patch("rules", rulesDraft(spec))}>按字典 {dictionary} 起个底稿</button>}
        {name === "format" && <button type="button" className="button small" onClick={() => patch("format", FORMAT_DRAFT)}>填入常用写法</button>}
      </div>)}
      {missingJson && <div className="error-note" role="status">四块里还没有出现“JSON”这个词。百炼的 JSON 模式要求提示词里有它，在“输出格式”里写上。</div>}
      <div className="prompt-save">
        <span className="muted">已填 {filled} / 5 块，拼起来 {assembled.length} 字</span>
        <button type="button" className="button primary" disabled={filled === 0} onClick={() => { setIncoming({ text: assembled, nonce: Date.now() }); setNotice("已放进下面的编辑区。检查一遍，点“保存成新版本”。"); }}>拼成一整段，放进编辑区</button>
      </div>
      {notice && <div className="ok-note" role="status">{notice}</div>}
    </Card>
    <Card title="最后存下来的一整段" note={`保存成新版本时，会记下它配的是字典 ${dictionary}。已有的搭配：${Object.entries(bindings).map(([prompt, dict]) => `${prompt} → ${dict}`).join("，")}。`}>
      <PromptEditor name="buyback_extract" incoming={incoming} onSaved={onSaved} ownOnly />
    </Card>
  </>;
}
