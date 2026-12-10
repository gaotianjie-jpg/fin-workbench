"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { parsePage } from "../../lib/pdfpage";
import { findQuote, visualWidth } from "../../lib/textmatch";

// 原件阅读器：给公告编号就显示 PDF，能翻页、缩放；给 target={{ page, quote }} 就翻到那一页，
// 用黄框标出原句（原句跨行也标得上），找不到时明说。
//   <PdfPanel announcementId="1221778728" target={{ page: 2, quote: "不超过人民币 6,000 万元" }} />
// 文字用的是 pdf.js 抽的，和后端核对用的 pdfplumber 文字只在空白上有出入，比较时两边都去掉空白。
const ASSETS = "/pdfjs/";
const ZOOMS = [0.6, 0.8, 1, 1.25, 1.5, 2, 2.5];

export function PdfPanel({ announcementId, target, height = "75vh" }) {
  const frame = useRef(null);
  const canvas = useRef(null);
  const [doc, setDoc] = useState(null);
  const [state, setState] = useState({ status: "loading", message: "" });
  const [page, setPage] = useState(1);
  const [pageText, setPageText] = useState("1");  // 页码框里正在输的字；合法了才真的翻页
  const [renderError, setRenderError] = useState("");
  const [zoom, setZoom] = useState(1);
  const [boxes, setBoxes] = useState([]);
  const [size, setSize] = useState({ width: 0, height: 0 });
  const [missing, setMissing] = useState(false);

  // 取原件。先自己取一遍字节，后端报的中文原因（没插盘、没归档）才拿得到。
  useEffect(() => {
    let cancelled = false;
    let opened = null;
    setDoc(null);
    setPage(1);
    setRenderError("");
    setState({ status: "loading", message: "" });
    (async () => {
      const response = await fetch(`/api/announcements/${encodeURIComponent(announcementId)}/pdf`);
      if (!response.ok) {
        const detail = await response.json().then(body => body.detail, () => null);
        throw new Error(typeof detail === "string" ? detail : `原件读取失败（${response.status}）`);
      }
      const data = new Uint8Array(await response.arrayBuffer());
      const pdfjs = await import("pdfjs-dist");
      pdfjs.GlobalWorkerOptions.workerSrc = ASSETS + "build/pdf.worker.min.mjs";
      opened = await pdfjs.getDocument({
        data, cMapUrl: ASSETS + "cmaps/", cMapPacked: true, standardFontDataUrl: ASSETS + "standard_fonts/",
        wasmUrl: ASSETS + "wasm/", iccUrl: ASSETS + "iccs/",
      }).promise;
      if (cancelled) return opened.destroy();
      setDoc(opened);
      setState({ status: "ready", message: "" });
    })().catch(failure => { if (!cancelled) setState({ status: "error", message: failure.message }); });
    return () => { cancelled = true; opened?.destroy(); };
  }, [announcementId]);

  // 外面点了某个字段：翻到它的页。
  useEffect(() => {
    if (doc && target?.page >= 1 && target.page <= doc.numPages) setPage(target.page);
  }, [doc, target]);

  const quote = target?.page === page ? target.quote : null;
  useEffect(() => { setPageText(String(page)); }, [page]);

  // 画当前页，再算原句的黄框。
  useEffect(() => {
    if (!doc) return undefined;
    let cancelled = false;
    let task = null;
    // 上一页画失败留下的报错，换页重画前先清掉，否则改回合法页码也恢复不了。
    setRenderError("");
    (async () => {
      const current = await doc.getPage(page);
      if (cancelled) return;
      const available = Math.max(320, (frame.current?.clientWidth || 800) - 24);
      const base = current.getViewport({ scale: 1 });
      const viewport = current.getViewport({ scale: (available / base.width) * zoom });
      const ratio = window.devicePixelRatio || 1;
      const element = canvas.current;
      element.width = Math.floor(viewport.width * ratio);
      element.height = Math.floor(viewport.height * ratio);
      setSize({ width: viewport.width, height: viewport.height });
      task = current.render({ canvas: element, viewport, transform: ratio === 1 ? undefined : [ratio, 0, 0, ratio, 0, 0] });
      await task.promise;
      if (cancelled) return;
      if (!quote) { setBoxes([]); setMissing(false); return; }
      const content = await current.getTextContent();
      const items = content.items.filter(item => typeof item.str === "string");
      const ranges = findQuote(items.map(item => item.str), quote);
      if (cancelled) return;
      if (!ranges) { setBoxes([]); setMissing(true); return; }
      const found = ranges.map(({ item, start, end }) => {
        const { str, transform, width, height: tall } = items[item];
        const total = visualWidth(str) || 1;
        const left = transform[4] + width * (visualWidth(str.slice(0, start)) / total);
        const right = transform[4] + width * (visualWidth(str.slice(0, end)) / total);
        const lineHeight = tall || Math.abs(transform[3]) || 10;
        const [x1, y1] = viewport.convertToViewportPoint(left, transform[5] - lineHeight * 0.22);
        const [x2, y2] = viewport.convertToViewportPoint(right, transform[5] + lineHeight * 0.9);
        return { left: Math.min(x1, x2) - 2, top: Math.min(y1, y2) - 1,
          width: Math.abs(x2 - x1) + 4, height: Math.abs(y2 - y1) + 2 };
      });
      // 同一行里挨着的文字块并成一个框，一行一个黄框。
      const merged = [];
      for (const box of found.sort((a, b) => a.top - b.top || a.left - b.left)) {
        const last = merged.at(-1);
        if (last && Math.abs(last.top - box.top) < last.height / 2 && box.left <= last.left + last.width + 8) {
          const right = Math.max(last.left + last.width, box.left + box.width);
          last.height = Math.max(last.height, box.height);
          last.width = right - last.left;
        } else merged.push({ ...box });
      }
      setBoxes(merged);
      setMissing(false);
      const first = merged[0];
      if (first && frame.current) frame.current.scrollTo({ top: Math.max(0, first.top - 120), behavior: "smooth" });
    })().catch(failure => {
      if (!cancelled && failure?.name !== "RenderingCancelledException") {
        setBoxes([]);
        setMissing(false);
        setRenderError("这一页画不出来：" + (failure?.message || "未知原因") + "。可以翻到别的页再回来。");
      }
    });
    return () => { cancelled = true; task?.cancel(); };
  }, [doc, page, zoom, quote]);

  const step = useCallback(delta => {
    const at = ZOOMS.indexOf(zoom);
    setZoom(ZOOMS[Math.min(ZOOMS.length - 1, Math.max(0, at + delta))]);
  }, [zoom]);
  const pages = doc?.numPages || 0;

  return <div className="pdf-panel">
    <div className="pdf-bar">
      <button type="button" className="button small" disabled={page <= 1} onClick={() => setPage(page - 1)}>上一页</button>
      <span className="pdf-page">第 <input type="text" inputMode="numeric" value={pageText} aria-label="页码"
        aria-invalid={parsePage(pageText, pages) == null}
        onChange={event => {
          // 只有 1 到总页数之间的整数才翻页；输到一半或输错了，停在当前页不动。
          setPageText(event.target.value);
          const next = parsePage(event.target.value, pages);
          if (next != null) setPage(next);
        }}
        onBlur={() => setPageText(String(page))} /> / {pages || "…"} 页</span>
      <button type="button" className="button small" disabled={!pages || page >= pages} onClick={() => setPage(page + 1)}>下一页</button>
      <span className="pdf-gap" />
      <button type="button" className="button small" disabled={zoom === ZOOMS[0]} onClick={() => step(-1)} aria-label="缩小">－</button>
      <span className="pdf-zoom">{Math.round(zoom * 100)}%</span>
      <button type="button" className="button small" disabled={zoom === ZOOMS.at(-1)} onClick={() => step(1)} aria-label="放大">＋</button>
      <button type="button" className="button small ghost" onClick={() => setZoom(1)}>适合宽度</button>
    </div>
    {quote && missing && <div className="pdf-miss" role="status">这一页没找到这句话。</div>}
    <div className="pdf-frame" ref={frame} style={{ height }}>
      {state.status === "loading" && <div className="loading" role="status"><span className="spinner" aria-hidden="true" />正在打开原件…</div>}
      {state.status === "error" && <div className="error-note" role="alert">{state.message}</div>}
      {state.status === "ready" && renderError && <div className="error-note" role="alert">{renderError}</div>}
      <div className="pdf-sheet" style={{ width: size.width || undefined, height: size.height || undefined,
        display: state.status === "ready" && !renderError ? "block" : "none" }}>
        <canvas ref={canvas} style={{ width: size.width, height: size.height }} />
        {boxes.map((box, index) => <span key={index} className="pdf-mark" style={box} />)}
      </div>
    </div>
  </div>;
}
