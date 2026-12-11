// 评测页面共用的写法：百分数、分差、层名。
export const percent = (value, digits = 1) => value == null ? "—" : `${(100 * value).toFixed(digits)}%`;
export const points = (value, digits = 1) => value == null ? "—" : `${value > 0 ? "+" : ""}${(100 * value).toFixed(digits)}`;

export const STRATA = {
  plan: "预案、方案", report: "股东大会通过、回购报告书", progress: "首次回购、进展", completion: "完成",
  termination: "终止", correction: "更正、补充", restricted: "限制性股票回购注销（干扰项）", other: "其他",
};

export const routeName = (route, thinking) => `${route}${thinking ? "（开思考）" : ""}`;
