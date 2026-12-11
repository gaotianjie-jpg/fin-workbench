import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";
import { component } from "./render-component.mjs";
import * as pdfpage from "../lib/pdfpage.js";

// 从核验页跳到跨页对比会卸载第一个阅读器。pdf.js 6 的销毁方法在加载任务上。
test("打开原件后离开页面会释放加载任务", async t => {
  const ready = Promise.withResolvers();
  const proxy = { numPages: 2 };
  let destroyed = 0;
  const stub = "export const GlobalWorkerOptions={}; export const getDocument=()=>globalThis.testPdfTask;";
  const hooks = registerHooks({ resolve(specifier, context, nextResolve) {
    return specifier === "pdfjs-dist" ? { url: "data:text/javascript,"+encodeURIComponent(stub), shortCircuit: true }
      : nextResolve(specifier,context);
  }});
  t.after(() => {hooks.deregister(); delete globalThis.testPdfTask;});
  proxy.loadingTask = {promise: Promise.resolve(proxy), async destroy(){destroyed++;}};
  globalThis.testPdfTask = proxy.loadingTask;
  t.mock.method(globalThis, "fetch", async () => new Response(new Uint8Array([1,2,3])));
  const effects = [];
  const react = {
    useEffect(fn){effects.push(fn);}, useRef(value){return {current:value};}, useCallback(fn){return fn;},
    useState(initial){return [initial, next => {
      if (next === proxy) ready.resolve();
      if (next?.status === "error") ready.reject(new Error(next.message));
    }];}
  };
  const {PdfPanel} = component("../components/ui/PdfPanel.js", {react, "../../lib/pdfpage": pdfpage, "../../lib/textmatch": {}});
  PdfPanel({announcementId:"demo"});
  const leave = effects[0]();
  await ready.promise;
  leave();
  assert.equal(destroyed,1);
});
