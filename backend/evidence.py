"""在规范化后的同一页内核对完整记号，并把命中区间映回原件文字。"""

import re
import unicodedata

INTEGER = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)"
NUMBER = rf"{INTEGER}(?:\.[0-9]+)?"
UNIT = r"(?:亿元|万元|元)"
AMOUNT = re.compile(rf"({INTEGER})(\.[0-9]+)?\s*({UNIT})")
CN_DATE = re.compile(r"([0-9]{4})\s*年\s*([0-9]{1,2})\s*月\s*([0-9]{1,2})\s*日")
ISO_DATE = re.compile(r"([0-9]{4})\s*-\s*([0-9]{2})\s*-\s*([0-9]{2})")
DATE = re.compile(rf"{CN_DATE.pattern}|{ISO_DATE.pattern}")
# 先消耗数字、分隔符及内部空白组成的整个串，再验证语法。无效的串也只消费一次。
NUMBER_RUN = re.compile(r"[\d.,]+(?:\s+[\d.,]+)*(?:[eE][+-]?\d+)?")
SPLIT_NUMBER = re.compile(r"[0-9.,]\s+[0-9.,]")
UNIT_AFTER = re.compile(rf"\s*{UNIT}")
RIGHT_ENDPOINT = re.compile(rf"\s*-\s*{NUMBER}\s*({UNIT})")
DASHES = str.maketrans(dict.fromkeys("−－﹣–—", "-"))


def normalized(text):
    return unicodedata.normalize("NFKC", text).translate(DASHES)


def _mapped_page(text):
    """位置按原文字符边界记录。NFKC 可以合并或展开字符，不能用规范化后的长度切原文。"""
    normal = normalized(text)
    if normal == text:
        return normal, range(len(text) + 1)

    # 只在可以独立规范化的字符簇之间切开。兼容字符展开后的内部没有原文边界。
    boundaries = {0: 0}
    begin = pos = 0
    for i in range(1, len(text) + 1):
        if i < len(text):
            following = unicodedata.normalize("NFKD", text[i])
            if unicodedata.combining(following[0]):
                continue
            if normalized(text[begin:i + 1]) != normalized(text[begin:i]) + normalized(text[i]):
                continue
        pos += len(normalized(text[begin:i]))
        boundaries[pos] = i
        begin = i
    return normal, boundaries


def _ranges(text, wanted, ignore=None):
    """返回所有重叠命中。忽略版面字符时仍保留每次命中的原文边界。"""
    positions = range(len(text))
    if ignore:
        positions = [i for i, ch in enumerate(text) if not ignore(ch)]
        text = "".join(text[i] for i in positions)
        wanted = "".join(ch for ch in wanted if not ignore(ch))
    if wanted:
        start = text.find(wanted)
        while start >= 0:
            yield positions[start], positions[start + len(wanted) - 1] + 1
            start = text.find(wanted, start + 1)


def _quote_filler(ch):
    return ch.isspace() or "\ue000" <= ch <= "\uf8ff"


def _positive(text, start, end):
    """横线左边有数字或带单位的端点时，右边才可以解释为区间上限。"""
    left = text[:start].rstrip().removesuffix("人民币").rstrip()
    if left.endswith(("负", "+")):
        return False
    if left.endswith("-"):
        left_end = left[:-1].rstrip()
        return bool(re.search(rf"[0-9](?:\s*{UNIT})?$", left_end))
    return not (left.endswith("(") and re.match(r"\s*(?:/股\s*)?\)", text[end:]))


def _numbers(text):
    for run in NUMBER_RUN.finditer(text):
        # 前导逗号可以是分句标点；千分位逗号左边的数字已在同一 run 内。
        digits = re.match(r"[,\s]*", run[0]).end()
        start, number_end = run.start() + digits, run.end()
        if re.fullmatch(NUMBER, text[start:number_end]):
            yield start, number_end


def _amounts(text, price):
    for start, number_end in _numbers(text):
        unit = UNIT_AFTER.match(text, number_end)
        if unit and _positive(text, start, unit.end()):
            yield start, unit.end()
            if price and text.startswith("/股", unit.end()):
                yield start, unit.end() + 2


def _dates(text):
    for match in DATE.finditer(text):
        start, end = match.span()
        left = text[:start].rstrip()
        if left and left[-1].isdigit():
            continue
        if end < len(text) and text[end].isdigit():
            continue
        # ISO 末位是数字。空白后的时刻是独立记号，其余断开的数字仍有歧义。
        tail = text[end:]
        if (text[end - 1].isdigit() and re.match(r"\s+\d", tail)
                and not re.match(r"\s+[0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?(?![0-9])", tail)):
            continue
        yield start, end


def _shared_unit(text, quote, raw):
    """只有引句确实包含该区间的左端时，才给出共用单位的诊断。"""
    wanted = AMOUNT.fullmatch(raw)
    if not wanted or "-" not in text:
        return False
    number = wanted[1] + (wanted[2] or "")
    for start, end in _numbers(text):
        if text[start:end] == number:
            right = RIGHT_ENDPOINT.match(text, end)
            if (right and right[1] == wanted[3]
                    and any(qs <= start and end <= qe for qs, qe in _ranges(text, quote, _quote_filler))):
                return True
    return False


def _utf16(text, index):
    return len(text[:index].encode("utf-16-le", errors="surrogatepass")) // 2


def locate(pages, name, item, kind, layout=False):
    """返回 (匹配证据, 失败原因)。layout 仅放宽版面比对，完整记号始终按页文判定。"""
    if not isinstance(item, dict) or set(item) != {"value", "page", "quote"}:
        return None, f"{name} 缺少字段值、页码或原句"
    value, page, quote = item["value"], item["page"], item["quote"]
    if (type(page) is not int or not 1 <= page <= len(pages)
            or not isinstance(quote, str) or not quote.strip()):
        return None, f"{name} 的原句未在指定页找到"
    source = pages[page - 1]
    text, boundaries = _mapped_page(source)
    quotes = _ranges(text, normalized(quote), _quote_filler if layout else None)
    raw = normalized(value) if isinstance(value, str) else ""
    tokens = None
    if kind == "金额":
        tokens = set(_amounts(text, name == "price_cap"))
    elif kind == "日期":
        tokens = set(_dates(text))

    reason = f"{name} 的原句未在指定页找到"
    for qs, qe in quotes:
        try:
            qstart, qend = boundaries[qs], boundaries[qe]
        except KeyError:
            continue
        reason = f"{name} 的字段值未逐字出现在原句中"
        if not raw.strip():
            break
        inside = text[qs:qe]
        if kind and SPLIT_NUMBER.search(raw):
            return None, f"{name} 的数字被空白隔开，无法确认是不是同一个数"
        for i, j in _ranges(inside, raw, str.isspace if layout else None):
            vs, ve = qs + i, qs + j
            if tokens is not None and (vs, ve) not in tokens:
                reason = f"{name} 不是原文中的完整{kind}"
                continue
            try:
                vstart, vend = boundaries[vs], boundaries[ve]
            except KeyError:
                continue
            return {
                "page": page, "quote": source[qstart:qend], "value": source[vstart:vend],
                "quote_start": _utf16(source, qstart), "quote_end": _utf16(source, qend),
                "value_start": _utf16(source, vstart), "value_end": _utf16(source, vend),
            }, None
    if name == "amount_lower" and _shared_unit(text, normalized(quote), raw):
        reason = f"{name} 区间左端与右端共用单位，原文没有逐字出现"
    return None, reason
