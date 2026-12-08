"""按日期和页保存进度。只有数据库整页提交成功后才移动断点。"""

import json
import os
import tempfile
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from pathlib import Path

from .rules import TradingCalendar, announced_time, available_at, security_code
from .source import PAGE_SIZE, official_url, valid_archive


@dataclass(frozen=True)
class Cursor:
    day: date
    page: int = 1
    total: int | None = None


class Checkpoint:
    def __init__(self, path: Path):
        self.path = path

    def load(self, start: date, end: date) -> Cursor:
        if not self.path.exists():
            return Cursor(start)
        state = json.loads(self.path.read_text(encoding="utf-8"))
        pos = Cursor(date.fromisoformat(state["day"]), state["page"], state["total"])
        if not start <= pos.day <= end or type(pos.page) is not int or pos.page < 1:
            raise ValueError("采集断点的日期或页码无效")
        if pos.page > 1 and (type(pos.total) is not int or pos.total <= (pos.page - 1) * PAGE_SIZE):
            raise ValueError("采集断点的总条数与页码不符")
        return pos

    def save(self, cursor: Cursor):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w", dir=self.path.parent, encoding="utf-8", delete=False
        ) as handle:
            path = Path(handle.name)
            try:
                json.dump(dict(asdict(cursor), day=cursor.day.isoformat()), handle)
                handle.flush()
                os.fsync(handle.fileno())
                os.replace(path, self.path)
            finally:
                path.unlink(missing_ok=True)

    def clear(self):
        self.path.unlink(missing_ok=True)


def string_field(item: dict, key: str) -> str:
    value = item[key]
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"公告字段缺失或不是字符串：{key}")
    return value


def catalog_row(item: dict, calendar: TradingCalendar) -> dict:
    code = security_code(string_field(item, "secCode"))
    title = string_field(item, "announcementTitle")
    aid = item["announcementId"]
    if type(aid) is int:
        aid = str(aid)
    if not isinstance(aid, str) or not aid.strip():
        raise ValueError("公告编号不能为空")
    millis = item["announcementTime"]
    announced = announced_time(millis)
    return {
        "announcement_id": aid,
        "security_code": code,
        "security_name": string_field(item, "secName"),
        "exchange": code[-2:],
        "title": title,
        "topic": "share_buyback" if "回购" in title else "other",
        "official_url": official_url(item["adjunctUrl"]),
        "announcement_time_ms": millis,
        "announced_at": announced,
        "available_at": available_at(announced, calendar),
        "local_path": None,
        "sha256": None,
    }


def run(start: date, end: date, pdf: str, data_dir: Path, calendar, source, store, checkpoint):
    if start > end or start < calendar.start or end > calendar.end:
        raise ValueError("采集范围无效或超出交易日历覆盖范围")
    if pdf not in ("none", "buyback", "all"):
        raise ValueError("未知 PDF 归档模式")
    pos = checkpoint.load(start, end)
    pages = 0
    while True:
        result = source.fetch(pos.day, pos.page)
        total = result["totalAnnouncement"]
        if type(total) is not int or total < 0:
            raise ValueError("来源返回的公告总条数无效")
        if pos.total is not None and total != pos.total:
            checkpoint.save(Cursor(pos.day))
            raise ValueError(f"{pos.day} 的目录总数已变化，再次执行将从当天第一页开始")
        items = result["announcements"]
        if items is None and total == 0:
            items = []
        expected = min(PAGE_SIZE, total - (pos.page - 1) * PAGE_SIZE)
        if not isinstance(items, list) or len(items) != expected:
            raise ValueError(f"{pos.day} 第 {pos.page} 页条数不符，断点已保留")

        unique = {}
        for item in items:
            row = catalog_row(item, calendar)
            unique.setdefault(row["announcement_id"], row)
        selected = [
            row for row in unique.values()
            if pdf == "all" or (pdf == "buyback" and row["topic"] == "share_buyback")
        ]
        if selected:
            prior = store.archives([row["announcement_id"] for row in selected])
            for row in selected:
                saved = prior.get(row["announcement_id"])
                if saved is None or not valid_archive(data_dir, saved):
                    current = source.archive(row["official_url"], data_dir)
                    if saved is not None and current.sha256 != saved.sha256:
                        raise ValueError(f"补下载的原件与既有校验码不符：{row['announcement_id']}")
                    saved = current
                row.update(local_path=saved.local_path, sha256=saved.sha256)

        store.commit_page(list(unique.values()))
        pages += 1
        if pos.page * PAGE_SIZE < total:
            pos = Cursor(pos.day, pos.page + 1, total)
        elif pos.day < end:
            pos = Cursor(pos.day + timedelta(days=1))
        else:
            checkpoint.clear()
            return pages
        checkpoint.save(pos)
