// 读后端的事件流（text/event-stream）。后端用 backend.common.llm.sse() 发出的事件：
//   {type:"reasoning", text}、{type:"text", text}，最后一定以 {type:"done", …} 或 {type:"error", detail} 收尾。
// 每来一个事件调一次 onEvent。正常收尾时返回那个收尾事件（done 或 error）；
// 没等到收尾事件流就断了（网络中断、后端重启、内容残缺），抛出带 incomplete: true 的错误，
// 调用方据此告诉用户"回答没有传完"，而不是把半句话当成完整回答。
export async function readEventStream(stream, onEvent) {
  const reader = stream.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  let last = null;
  const handle = block => {
    for (const line of block.split("\n")) {
      if (!line.startsWith("data:")) continue;
      let event;
      try {
        event = JSON.parse(line.slice(5));
      } catch {
        throw incomplete();
      }
      last = event;
      onEvent(event);
    }
  };
  for (;;) {
    const { value, done } = await reader.read().catch(cause => {
      if (cause?.name === "AbortError") throw cause;
      throw incomplete(cause);
    });
    if (done) break;
    buffer += value.replaceAll("\r\n", "\n");
    let end;
    while ((end = buffer.indexOf("\n\n")) !== -1) {
      handle(buffer.slice(0, end));
      buffer = buffer.slice(end + 2);
    }
  }
  if (buffer.trim()) handle(buffer);
  if (last?.type === "done" || last?.type === "error") return last;
  throw incomplete();
}

function incomplete(cause) {
  return Object.assign(new Error("回答没有传完，连接中断了", { cause }), { incomplete: true });
}
