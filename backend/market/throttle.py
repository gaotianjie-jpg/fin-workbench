"""课前批处理共用一个时钟，连 AKShare 分页和重定向的请求也计数。"""

import fcntl
import os
import time
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from requests.adapters import HTTPAdapter


@contextmanager
def limited_http(path=None):
    """仅用于宿主机批处理。不同进程对同一文件加锁，保证请求至少间隔一秒。"""
    path = Path(path or os.getenv("MARKET_RATE_FILE") or
                Path.home() / ".fin-workbench-data/reports/04/http.clock")
    path.parent.mkdir(parents=True, exist_ok=True)
    original = HTTPAdapter.send
    counts = {"requests": 0}

    def send(adapter, request, *args, **kwargs):
        host = (urlsplit(request.url).hostname or "").lower()
        allowed = ("eastmoney.com", "swsresearch.com", "sina.com.cn",
                   "sina.cn", "qq.com", "gtimg.cn", "gtimg.com")
        if not any(host == domain or host.endswith("." + domain) for domain in allowed):
            raise ValueError(f"数据网址未列入本批处理的数据源：{host}")
        with path.open("a+") as clock:
            fcntl.flock(clock, fcntl.LOCK_EX)
            clock.seek(0)
            previous = float(clock.read() or 0)
            delay = previous + 1.05 - time.time()
            if delay > 0:
                time.sleep(delay)
            clock.seek(0)
            clock.truncate()
            clock.write(str(time.time()))
            clock.flush()
        counts["requests"] += 1
        response = original(adapter, request, *args, **kwargs)
        response.raise_for_status()
        return response

    with patch.object(HTTPAdapter, "send", send):
        yield counts
