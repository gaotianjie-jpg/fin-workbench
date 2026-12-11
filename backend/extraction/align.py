"""在模型给出的原句范围内恢复页文写法，逐字段标记经过版面对齐的证据。"""

from backend.buyback import FIELDS, _match_evidence


def align_field(pages, name, item):
    """原句中允许版面空白和项目符号差异。字段值逐字保留所有非空白字符。"""
    found, _ = _match_evidence(pages, name, item, layout=True)
    if found is not None:
        return {k: found[k] for k in ("value", "page", "quote")}
    return None


def align_response(pages, response):
    """返回（对齐后的回答，被对齐过的字段名集合）。"""
    if not isinstance(response, dict):
        return response, set()
    aligned, changed = dict(response), set()
    for name in FIELDS:
        item = response.get(name)
        if item is None:
            continue
        exact, _ = _match_evidence(pages, name, item)
        if exact:
            fixed = {k: exact[k] for k in ("value", "page", "quote")}
        else:
            fixed = align_field(pages, name, item)
        if fixed is not None and fixed != item:
            aligned[name] = fixed
            changed.add(name)
    return aligned, changed
