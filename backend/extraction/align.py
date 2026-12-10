"""把模型抄的原句和字段值对回原文里一字不差的那一段。

实测模型抄对了内容、却常在版面的空白上走样：把相邻两行直接拼成一句，或者丢掉数字和单位
之间的空格。核对规则本身不放松（原句必须逐字在那一页里），这里只在核对之前做一件确定性的
事：在模型给的原句边界之内，忽略空白（空格、换行、制表、全角空格）去原文里找同一串字，
找到就换成原文的写法，并在证据里标 aligned。三条界线：

- 不延长原句。字段值必须落在对齐后的原句之内，模型没抄到的字不替它补。
- 原句里值以外的地方可以忽略符号字体留下的私用区字符（版面上的项目符号）；字段值里不行，
  值的每一个非空白字符都要在原文里。
- 对齐出来的结果照样过 backend.buyback 的全部核对：数字被空白隔开、紧挨着别的数字的都判
  不通过。内容有出入的（数字不同、字不同）本来就对不上。
"""

from backend.buyback import FIELDS, _evidence_problem


def _is_filler(char):
    # 空白，以及符号字体留下的私用区字符。只在定位原句时忽略。
    return char.isspace() or "\ue000" <= char <= "\uf8ff"


def _squeeze(text, ignorable):
    """去掉可忽略字符，同时记下每个保留字符在原文里的位置。"""
    kept, positions = [], []
    for index, char in enumerate(text):
        if not ignorable(char):
            kept.append(char)
            positions.append(index)
    return "".join(kept), positions


def _find_all(haystack, needle):
    start = haystack.find(needle)
    while start != -1:
        yield start, start + len(needle)
        start = haystack.find(needle, start + 1)


def align_field(pages, name, item):
    """item 逐字核对不过时，尝试对回原文；对不上返回 None。"""
    if not isinstance(item, dict) or set(item) != {"value", "page", "quote"}:
        return None
    value, page, quote = item["value"], item["page"], item["quote"]
    if type(page) is not int or not 1 <= page <= len(pages):
        return None
    if not isinstance(value, str) or not isinstance(quote, str):
        return None
    text = pages[page - 1]
    squeezed, positions = _squeeze(text, _is_filler)
    wanted_quote = _squeeze(quote, _is_filler)[0]
    wanted_value = _squeeze(value, str.isspace)[0]
    if not wanted_quote or not wanted_value:
        return None
    for quote_start, quote_end in _find_all(squeezed, wanted_quote):
        exact_quote = text[positions[quote_start]:positions[quote_end - 1] + 1]
        inside, inside_positions = _squeeze(exact_quote, str.isspace)
        for value_start, value_end in _find_all(inside, wanted_value):
            candidate = {
                "value": exact_quote[inside_positions[value_start]:inside_positions[value_end - 1] + 1],
                "page": page,
                "quote": exact_quote,
            }
            if _evidence_problem(pages, name, candidate) is None:
                return candidate
    return None


def align_response(pages, response):
    """返回（对齐后的回答，被对齐过的字段名集合）。逐字核对本来就过的字段原样不动。"""
    if not isinstance(response, dict):
        return response, set()
    aligned, changed = dict(response), set()
    for name in FIELDS:
        item = response.get(name)
        if item is None or _evidence_problem(pages, name, item) is None:
            continue
        fixed = align_field(pages, name, item)
        if fixed is not None:
            aligned[name] = fixed
            changed.add(name)
    return aligned, changed
