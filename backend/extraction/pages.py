"""读公告原件：按页取文字、把原件流出来。抽取、知识库、解析对比都从这里读。"""

import hashlib
import threading
from collections import OrderedDict
from contextlib import contextmanager

import pdfplumber

from backend.catalog.pdf_volume import VolumeUnavailable, open_pdf_root, require_pdf_volume
from backend.catalog.rules import announced_time
from backend.catalog.source import Archive, read_archive
from backend.common import db

ANNOUNCEMENT = """
    SELECT announcement_id, security_code, security_name, code_needs_review, title, topic,
           local_path, sha256, announcement_time_ms, available_at
    FROM raw_announcements WHERE announcement_id = %s
"""
# 最近读过的原件的页文字，省得核验页来回点字段时反复解析同一份 PDF。
_cache: OrderedDict[str, list[str]] = OrderedDict()
_cache_lock = threading.Lock()
CACHE_SIZE = 32


class OriginalUnavailable(Exception):
    """原件读不了。status_code 是建议回给网页的 HTTP 状态。"""

    def __init__(self, status_code, detail):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def load_announcement(announcement_id, conn=None):
    """取一份公告读原件要用的那几列；找不到返回 None。"""
    if conn is not None:
        return conn.execute(ANNOUNCEMENT, (announcement_id,)).fetchone()
    with db.connect() as own:
        return own.execute(ANNOUNCEMENT, (announcement_id,)).fetchone()


@contextmanager
def open_original(item):
    """打开一份公告的原件，给出二进制流。item 要有 local_path、sha256、announcement_time_ms。

    盘没插报 503"请插上 Lexar 外置盘"，没归档或文件读不了报 409。
    """
    try:
        with open_pdf_root() as root_fd:
            if not item["local_path"] or not item["sha256"]:
                raise OriginalUnavailable(409, "此公告尚未归档原件")
            archive = Archive(item["local_path"], item["sha256"])
            year = announced_time(item["announcement_time_ms"]).year
            with read_archive(root_fd, archive, year) as stream:
                yield stream
    except VolumeUnavailable as exc:
        raise OriginalUnavailable(503, str(exc)) from exc
    except (OSError, ValueError) as exc:
        # 读文件时断开挂载也按缺盘报告，盘仍在才报告单个原件不可读。
        try:
            require_pdf_volume()
        except VolumeUnavailable as missing:
            raise OriginalUnavailable(503, str(missing)) from missing
        raise OriginalUnavailable(409, "无法读取归档原件，请核对外盘上的年份目录和文件") from exc


def read_pages(item):
    """返回原件每一页的文字（下标 0 是第 1 页）。先核对 SHA-256，再用 pdfplumber 取字。"""
    with _cache_lock:
        cached = _cache.get(item["sha256"] or "")
        if cached is not None:
            _cache.move_to_end(item["sha256"])
            return list(cached)
    with open_original(item) as stream:
        pages = pdf_text(stream, item["sha256"])
    with _cache_lock:
        _cache[item["sha256"]] = pages
        while len(_cache) > CACHE_SIZE:
            _cache.popitem(last=False)
    return list(pages)


def announcement_pages(announcement_id):
    """按公告编号直接取页文字。找不到公告报 404。"""
    item = load_announcement(announcement_id)
    if item is None:
        raise OriginalUnavailable(404, "找不到这份公告")
    return read_pages(item)


def pdf_text(stream, sha256):
    try:
        if hashlib.file_digest(stream, "sha256").hexdigest() != sha256:
            raise OriginalUnavailable(409, "原件的 SHA-256 与目录记录不一致")
        stream.seek(0)
        with pdfplumber.open(stream) as pdf:
            pages = [page.extract_text() or "" for page in pdf.pages]
    except (OriginalUnavailable, OSError):
        raise
    except Exception as exc:
        # 截断、加密或损坏的原件可能触发底层解析库的不同异常。
        raise OriginalUnavailable(422, "原件无法解析成带页码的文本") from exc
    if not any(page.strip() for page in pages):
        raise OriginalUnavailable(422, "原件没有可抽取的文本")
    return pages
