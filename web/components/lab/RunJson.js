"use client";

import { useEffect, useState } from "react";
import { api } from "../../lib/client";

const pretty = value => JSON.stringify(value, null, 2);

// 一次调用的请求和返回原样（密钥已打码）。流式返回是一片一片来的，另给拼好的全貌。
export default function RunJson({ runId, onClose }) {
  const [run, setRun] = useState(null);
  const [error, setError] = useState("");
  const [tab, setTab] = useState("request");

  useEffect(() => {
    let cancelled = false;
    setRun(null);
    setError("");
    api(`/lab/runs/${runId}`).then(data => { if (!cancelled) setRun(data); }, failure => { if (!cancelled) setError(failure.message); });
    return () => { cancelled = true; };
  }, [runId]);

  if (error) return <div className="error-note" role="alert">{error}</div>;
  if (!run) return <div className="loading"><span className="spinner" aria-hidden="true" />读取中…</div>;
  const request = run.request_json;
  const response = run.response_json;
  if (!request) return <div className="empty">这一次没有发出请求：{run.error || "没有留档"}</div>;
  const tabs = [["request", "请求（发给网关的）"],
    response?.stream ? ["assembled", "返回（分片拼好的全貌）"] : ["response", "返回（网关回的）"],
    ...(response?.stream ? [["chunks", `返回的原始分片（${response.chunks.length} 片）`]] : [])];
  const shown = tab === "request" ? { 地址: `${request.method} ${request.url}`, 请求头: request.headers, 请求体: request.body }
    : tab === "chunks" ? response.chunks
    : { 状态码: response?.status, 响应头: response?.headers, 响应体: response?.stream ? response.assembled : response?.body };
  return <div>
    <div className="pill-row" role="tablist">
      {tabs.map(([key, label]) => <button key={key} type="button" role="tab" aria-selected={tab === key} className={tab === key ? "on" : ""} onClick={() => setTab(key)}>{label}</button>)}
      {onClose && <button type="button" onClick={onClose}>收起</button>}
    </div>
    {tab === "request" && <ul className="json-guide">
      <li><code>model</code>：用网关里的哪条路由。程序只认这个名字，背后接哪款模型在网关配置里定。</li>
      <li><code>messages</code>：发给模型的话。<code>system</code> 是系统提示词，<code>user</code> 是这一次要它读的公告全文。</li>
      <li><code>enable_thinking</code>：开不开思考。<code>response_format</code>：要求只回一个 JSON 对象。<code>temperature</code>：温度，没有这一格就是模型默认。</li>
      <li>请求头里的 <code>authorization</code> 是网关发的虚拟密钥，这里只留了最后四位。</li>
    </ul>}
    {tab !== "request" && tab !== "chunks" && <ul className="json-guide">
      <li>状态码 <code>200</code> 成功；<code>429</code> 调用太频繁（限流）；<code>422</code> 且 type 是 <code>budget_exceeded</code> 是预算用完；<code>401</code> 密钥不对；<code>500</code> 以上是服务端出错。</li>
      <li><code>choices[0].message.content</code> 是正式回答；<code>reasoning_content</code> 是思考过程（关了思考就没有）。<code>finish_reason</code>：<code>stop</code> 正常写完，<code>length</code> 写到长度上限被截断。</li>
      <li><code>usage</code>：<code>prompt_tokens</code> 输入、<code>completion_tokens</code> 输出（含思考）、<code>reasoning_tokens</code> 其中思考。算钱以这里为准。</li>
      <li>响应头 <code>x-litellm-model-name</code> 是实际干活的模型，<code>x-litellm-response-cost</code> 是网关记的美元数{response?.stream ? "（流式时在最后一片的 usage.cost 里）" : ""}。</li>
    </ul>}
    {tab === "chunks" && <p className="json-guide">流式返回把回答切成很多片陆续送来，每片的 <code>delta.content</code> 是新写出的几个字，最后一片带 <code>usage</code>。第一片正文到达的时刻就是首字延迟。</p>}
    <pre className="json-view">{pretty(shown)}</pre>
  </div>;
}
