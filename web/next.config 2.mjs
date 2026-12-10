// next dev 默认会往 web/ 里生成一份给 AI 代理看的 AGENTS.md，十来个工作流各生成一份容易互相冲突，这里关掉。
// Next 16 的写法和旧版不同的地方，查 node_modules/next/dist/docs/。
export default {
  agentRules: false,
  experimental: { agentUpgrade: false },
};
