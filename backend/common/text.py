"""模型输出进入 HTTP 或 PostgreSQL 前使用可编码的 Unicode 文本。"""

import re

_INVALID_TEXT = re.compile(r"[\x00\ud800-\udfff]")


def clean_text(value: str) -> str:
    """保留 Unicode 字符，将孤立代理码和 PostgreSQL 不支持的 NUL 替换为 U+FFFD。"""
    return _INVALID_TEXT.sub("�", value)
