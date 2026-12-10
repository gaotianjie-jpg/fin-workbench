"""巨潮目录、原件读取及内容寻址归档。"""

import hashlib
import json
import os
import random
import re
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from urllib.parse import urlencode, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .pdf_volume import DIRECTORY

CATALOG_URL = "http://www.cninfo.com.cn/new/hisAnnouncement/query"
STATIC_URL = "http://static.cninfo.com.cn/"
PAGE_SIZE = 30
MAX_PAGES = 100
PLATES = ("sh", "sz", "bj")
RETRIES = 5
RETRY_WAITS = (5, 15, 30, 60, 120)


def query_total(result: dict) -> int:
    total = result.get("totalAnnouncement")
    if type(total) is not int or total < 0:
        raise ValueError("目录接口缺少有效的 totalAnnouncement")
    return total


def official_url(adjunct: str) -> str:
    """只接受原件站点下的相对地址，避免由响应指定其他主机。"""
    if not isinstance(adjunct, str) or not adjunct.strip():
        raise ValueError("原件链接为空")
    parts = urlsplit(adjunct)
    if parts.scheme or parts.netloc or "\\" in adjunct or adjunct.startswith("//"):
        raise ValueError("原件链接须为站内路径")
    return urljoin(STATIC_URL, adjunct)


class CheckedRedirect(HTTPRedirectHandler):
    def __init__(self, before_request):
        super().__init__()
        self.before_request = before_request

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        dest = urlsplit(newurl)
        if dest.scheme not in ("http", "https") or dest.netloc != urlsplit(req.full_url).netloc:
            raise ValueError("来源站点发生跨站跳转，已停止抓取")
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None:
            self.before_request()
        return redirected


@dataclass(frozen=True)
class Archive:
    local_path: str
    sha256: str


def archive_filename(archive: Archive, year: int) -> str:
    if not re.fullmatch(r"[0-9a-f]{64}", archive.sha256):
        raise ValueError("原件校验码格式无效")
    name = f"{archive.sha256}.pdf"
    # 旧登记指向 pdfs/摘要.pdf；迁到外盘后仍能按公告的上海年份读取。
    if archive.local_path not in (f"pdfs/{name}", f"{year}/{name}"):
        raise ValueError("原件路径与年份或校验码不符")
    return name


@contextmanager
def year_directory(root_fd, year, *, create=False):
    name = str(year)
    if not re.fullmatch(r"[0-9]{4}", name):
        raise ValueError("原件归档年份无效")
    if create:
        try:
            os.mkdir(name, dir_fd=root_fd)
        except FileExistsError:
            pass
    fd = os.open(name, DIRECTORY, dir_fd=root_fd)
    try:
        yield fd
    finally:
        os.close(fd)


@contextmanager
def read_archive(root_fd, archive: Archive, year: int):
    name = archive_filename(archive, year)
    with (
        year_directory(root_fd, year) as folder,
        os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=folder), "rb") as stream,
    ):
        yield stream


def valid_archive(root_fd, archive: Archive, year: int) -> bool:
    try:
        with read_archive(root_fd, archive, year) as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest() == archive.sha256
    except FileNotFoundError:
        return False


class CatalogSource:
    def __init__(self):
        self.opener = build_opener(CheckedRedirect(self.before_request))
        self.last_request = None
        self.request_count = 0

    def before_request(self):
        # 按请求开始时刻计时。重启后的首个请求也留足间隔，响应耗时计入后续间隔。
        interval = random.uniform(1.0, 1.05)
        delay = interval if self.last_request is None else self.last_request + interval - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        self.last_request = time.monotonic()
        self.request_count += 1

    def open(self, request: Request):
        request.add_header("User-Agent", "fin-workbench/0.1")
        request.add_header("Referer", "http://www.cninfo.com.cn/")
        self.before_request()
        return self.opener.open(request, timeout=45)

    def fetch(self, day: date, page: int, *, plate: str, order: str = "asc",
              category: str = "", trade: str = "", sort_name: str = "time",
              hours: tuple[str, str] | None = None, stock: str = ""):
        if type(page) is not int or not 1 <= page <= MAX_PAGES:
            raise ValueError(f"目录页码必须在 1 至 {MAX_PAGES} 之间")
        if order not in ("asc", "desc") or sort_name not in ("time", "code") or not plate:
            raise ValueError("请指定板块以及有效的排序字段和方向")
        form = {
            "pageNum": page, "pageSize": PAGE_SIZE, "column": "szse", "tabName": "fulltext",
            "plate": plate, "stock": stock, "searchkey": "", "secid": "", "category": category,
            "trade": trade, "seDate": f"{day} {hours[0]}~{day} {hours[1]}" if hours else f"{day}~{day}",
            "sortName": sort_name, "sortType": order,
            "isHLtitle": "true",
        }
        body = urlencode(form).encode("ascii")
        # 网络超时或来源偶发出错时退避重试，免得一次抖动让整天的采集作废。
        for attempt in range(RETRIES + 1):
            try:
                with self.open(Request(CATALOG_URL, data=body)) as response:
                    return json.load(response)
            except (OSError, ValueError) as error:
                if attempt == RETRIES:
                    raise
                wait = RETRY_WAITS[min(attempt, len(RETRY_WAITS) - 1)]
                print(f"目录请求失败（{error}），{wait} 秒后第 {attempt + 1} 次重试", flush=True)
                time.sleep(wait)
        raise AssertionError("不会到这里")

    def archive(self, url: str, root_fd: int, year: int, expected_sha=None) -> Archive:
        with year_directory(root_fd, year, create=True) as folder, self.open(Request(url)) as response:
            temp_name = f"{uuid.uuid4().hex}.part"
            temp_fd = os.open(temp_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666, dir_fd=folder)
            try:
                digest = hashlib.sha256()
                size = 0
                with os.fdopen(temp_fd, "wb") as handle:
                    chunk = response.read(1024)
                    if b"%PDF-" not in chunk:
                        raise ValueError("原件缺少 PDF 文件头")
                    while chunk:
                        handle.write(chunk)
                        digest.update(chunk)
                        size += len(chunk)
                        chunk = response.read(1024 * 1024)
                    expected = response.headers.get("Content-Length")
                    if expected is not None and int(expected) != size:
                        raise ValueError("原件下载长度与来源声明不一致")
                    checksum = digest.hexdigest()
                    if expected_sha and checksum != expected_sha:
                        raise ValueError("补下载的原件与既有校验码不符")
                    handle.flush()
                    os.fsync(handle.fileno())
                name = f"{checksum}.pdf"
                os.replace(temp_name, name, src_dir_fd=folder, dst_dir_fd=folder)
                return Archive(f"{year}/{name}", checksum)
            finally:
                try:
                    os.unlink(temp_name, dir_fd=folder)
                except FileNotFoundError:
                    pass
