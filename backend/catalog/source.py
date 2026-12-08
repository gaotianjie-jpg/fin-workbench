"""巨潮目录、原件读取及内容寻址归档。"""

import hashlib
import json
import os
import random
import re
import tempfile
import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

CATALOG_URL = "http://www.cninfo.com.cn/new/hisAnnouncement/query"
STATIC_URL = "http://static.cninfo.com.cn/"
PAGE_SIZE = 30


def official_url(adjunct: str) -> str:
    """只接受原件站点下的相对地址，避免由响应指定其他主机。"""
    if not isinstance(adjunct, str) or not adjunct.strip():
        raise ValueError("原件链接为空")
    parts = urlsplit(adjunct)
    if parts.scheme or parts.netloc or "\\" in adjunct or adjunct.startswith("//"):
        raise ValueError("原件链接须为站内路径")
    return urljoin(STATIC_URL, adjunct)


class CheckedRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        dest = urlsplit(newurl)
        if dest.scheme not in ("http", "https") or dest.netloc != urlsplit(req.full_url).netloc:
            raise ValueError("来源站点发生跨站跳转，已停止抓取")
        # 跟随跳转也会发出请求。
        time.sleep(random.uniform(1.0, 1.5))
        return super().redirect_request(req, fp, code, msg, headers, newurl)


@dataclass(frozen=True)
class Archive:
    local_path: str
    sha256: str


def valid_archive(data_dir: Path, archive: Archive) -> bool:
    if not re.fullmatch(r"[0-9a-f]{64}", archive.sha256):
        return False
    if archive.local_path != f"pdfs/{archive.sha256}.pdf":
        return False
    path = data_dir / archive.local_path
    if not path.is_file():
        return False
    with path.open("rb") as handle:
        digest = hashlib.sha256()
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest() == archive.sha256


class CatalogSource:
    def __init__(self):
        self.opener = build_opener(CheckedRedirect())

    def open(self, request: Request):
        # 等上一个请求完全结束再等待，目录、下载、跨进程重启均有至少一秒间隔。
        time.sleep(random.uniform(1.0, 1.5))
        request.add_header("User-Agent", "fin-workbench/0.1")
        request.add_header("Referer", "http://www.cninfo.com.cn/")
        return self.opener.open(request, timeout=45)

    def fetch(self, day: date, page: int):
        form = {
            "pageNum": page, "pageSize": PAGE_SIZE, "column": "szse", "tabName": "fulltext",
            "plate": "", "stock": "", "searchkey": "", "secid": "", "category": "",
            "trade": "", "seDate": f"{day}~{day}", "sortName": "", "sortType": "",
            "isHLtitle": "true",
        }
        request = Request(CATALOG_URL, data=urlencode(form).encode("ascii"))
        with self.open(request) as response:
            return json.load(response)

    def archive(self, url: str, data_dir: Path) -> Archive:
        dest = data_dir / "pdfs"
        dest.mkdir(parents=True, exist_ok=True)
        with (
            self.open(Request(url)) as response,
            tempfile.NamedTemporaryFile(dir=dest, suffix=".part", delete=False) as handle,
        ):
            temp_path = Path(handle.name)
            try:
                digest = hashlib.sha256()
                first = response.read(1024)
                if b"%PDF-" not in first:
                    raise ValueError("原件缺少 PDF 文件头")
                size = 0
                chunk = first
                while chunk:
                    handle.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
                    chunk = response.read(1024 * 1024)
                expected = response.headers.get("Content-Length")
                if expected is not None and int(expected) != size:
                    raise ValueError("原件下载长度与来源声明不一致")
                handle.flush()
                os.fsync(handle.fileno())
                checksum = digest.hexdigest()
                os.replace(temp_path, dest / f"{checksum}.pdf")
                return Archive(f"pdfs/{checksum}.pdf", checksum)
            finally:
                temp_path.unlink(missing_ok=True)
