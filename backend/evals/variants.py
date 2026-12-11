"""换个说法问：同一份原文，换一版意思相同的指令再抽一遍，输出应当不变。

两种换法，都不动公告原文：
- reorder：在提示词末尾要求按相反的字段顺序输出（只调顺序，不花钱）。
- reword：请便宜档模型把系统提示词换一种措辞重写，意思、规矩、字段名、输出格式不变。
  改写稿存成提示词 buyback_extract_alt 的一个版本，网页上能看，同一版只改写一次。
评测缺省两样一起做（reword+reorder）。
"""

from backend.buyback import FIELDS
from backend.common import llm, prompts

PROMPT_NAME = "buyback_extract"
ALT_NAME = "buyback_extract_alt"
REWORD_ROUTE = "qwen-flash"
VARIANTS = {"reorder": "只调字段顺序", "reword": "只改措辞", "reword+reorder": "改措辞并调字段顺序"}
DEFAULT = "reword+reorder"
REWORD_INSTRUCTION = """你是提示词编辑。把用户给的这份系统提示词换一种说法重写一遍，要求：
1. 意思完全不变：每一条规矩、每一个字段的定义、每一条反例、输出格式都要保留，不增不减。
2. 换措辞、换句式、换段落里的叙述顺序；字段的英文名、JSON 的键名、示例里的数字和原文片段一个字都不能改。
3. 不要加解释，不要加标题"改写稿"，直接输出改写后的完整提示词。"""
REORDER_NOTE = "\n\n# 补充\n\n输出 JSON 对象时，八个键按这个顺序写：{order}。每个键的填法和上面的要求完全一样。"


def reorder(body):
    return body + REORDER_NOTE.format(order="、".join(reversed(FIELDS)))


def reworded(prompt_version, *, create=True):
    """取这一版提示词的改写稿；没有就调模型改写一次并存起来。"""
    version = f"{prompt_version}-alt"
    try:
        return prompts.get(ALT_NAME, version).body
    except prompts.PromptUnavailable:
        if not create:
            raise
    original = prompts.get(PROMPT_NAME, prompt_version).body
    for attempt in range(3):
        answer = llm.chat(
            [{"role": "system", "content": REWORD_INSTRUCTION}, {"role": "user", "content": original}],
            route=REWORD_ROUTE, purpose="eval_reword", temperature=0.7,
        )
        body = answer.text.strip()
        # 改写稿不能丢东西：太短、缺字段名的不要，重来。
        if len(body) >= len(original) * 0.5 and all(name in body for name in FIELDS):
            break
        if attempt == 2:
            raise llm.LLMBadResponse("改写稿丢了内容（太短或缺字段名），请重试")
    prompts.save(ALT_NAME, body, version=version,
                 note=f"评测用：{PROMPT_NAME} {prompt_version} 的等价改写稿（{REWORD_ROUTE} 生成）")
    return body


def prompt_body(prompt_version, variant):
    """返回变体运行实际发给模型的系统提示词。"""
    if variant not in VARIANTS:
        raise ValueError(f"不认识的变体 {variant}，可选 {'、'.join(VARIANTS)}")
    body = reworded(prompt_version) if "reword" in variant else prompts.get(PROMPT_NAME, prompt_version).body
    return reorder(body) if "reorder" in variant else body
