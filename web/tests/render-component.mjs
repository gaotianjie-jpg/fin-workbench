import { createRequire } from "node:module";
import { readFileSync } from "node:fs";

const require = createRequire(import.meta.url);
export function component(name, imports) {
  const source = readFileSync(new URL(name, import.meta.url), "utf8");
  const { code } = require("next/dist/compiled/babel/core").transformSync(source, {
    babelrc: false, configFile: false,
    presets: [[require("next/dist/compiled/babel/preset-react").default, { runtime: "automatic" }]],
    plugins: [require("next/dist/compiled/babel/plugin-transform-modules-commonjs")],
  });
  const exports = {};
  Function("exports", "require", code)(exports, id => imports[id] || require(id));
  return exports;
}
