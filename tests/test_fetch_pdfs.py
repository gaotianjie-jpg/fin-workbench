"""补下载原件：单份失败不让整批作废，撤下的原件不反复重试。"""

from urllib.error import HTTPError

from backend.catalog import fetch_pdfs
from backend.catalog.source import Archive


class FakeConn:
    def __init__(self, ids):
        self.pending = list(ids)
        self.saved = {}

    def execute(self, sql, params):
        if sql is fetch_pdfs.PENDING:
            rows = [(aid, f"http://static.example/{aid}.PDF", 1741060800123)
                    for aid in self.pending[: params[1]]]
            return type("Cursor", (), {"fetchall": lambda self: rows})()
        path, sha, aid = params
        self.saved[aid] = (path, sha)
        self.pending.remove(aid)


class FakeSource:
    def __init__(self, broken=(), flaky=()):
        self.broken, self.flaky, self.calls = set(broken), set(flaky), []

    def archive(self, url, root_fd, year):
        aid = url.rsplit("/", 1)[1].removesuffix(".PDF")
        self.calls.append(aid)
        if aid in self.broken:
            raise HTTPError(url, 404, "Not Found", None, None)
        if aid in self.flaky:
            self.flaky.remove(aid)
            raise TimeoutError("timed out")
        return Archive(f"{year}/{aid}.pdf", "0" * 64)


def run(conn, source, limit, monkeypatch):
    monkeypatch.setattr(fetch_pdfs, "sleep", lambda seconds: None)
    monkeypatch.setattr(fetch_pdfs, "require_pdf_volume", lambda: None)
    return fetch_pdfs.fetch(conn, source, 0, "share_buyback", limit, batch=2, report=lambda *a, **k: None)


def test_gone_is_skipped_once_and_rest_archived(monkeypatch):
    conn, source = FakeConn("abcde"), FakeSource(broken="b")
    done, failed = run(conn, source, 10, monkeypatch)
    assert done == 4 and set(conn.saved) == set("acde")
    assert failed == {"b": "HTTP 404"} and source.calls.count("b") == 1


def test_timeout_is_retried(monkeypatch):
    conn, source = FakeConn("ab"), FakeSource(flaky="a")
    done, failed = run(conn, source, 10, monkeypatch)
    assert done == 2 and not failed and source.calls.count("a") == 2


def test_limit_stops_early(monkeypatch):
    conn, source = FakeConn("abcde"), FakeSource()
    done, _ = run(conn, source, 3, monkeypatch)
    assert done == 3 and len(conn.saved) == 3
