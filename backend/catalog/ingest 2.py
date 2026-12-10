"""按上海自然日核对来源、写入目录；未完成日的查询页缓存在仓库外。"""

import json
import sqlite3
from collections import defaultdict
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from datetime import date, timedelta
from itertools import batched
from pathlib import Path
from time import monotonic

from .pdf_volume import open_pdf_root
from .rules import TradingCalendar, announced_time, available_at, security_code
from .source import MAX_PAGES, PAGE_SIZE, PLATES, official_url, query_total, valid_archive


@dataclass(frozen=True)
class Query:
    plate: str
    trade: str = ""
    category: str = ""
    hours: tuple[str, str] | None = None
    stock: str = ""

    @property
    def stage(self):
        if self.stock:
            return "证券补查"
        if self.hours:
            return "时段"
        if self.category:
            return "公告类别"
        if self.trade:
            return "行业"
        return "板块" if self.plate in PLATES else "子板块"


# 先试互斥子板块，再按行业补齐；分类标签可能重叠，始终按父查询的编号并集核对。
SUBPLATES = {"sh": ("shmb", "shkcp"), "sz": ("szmb", "szcy")}
TRADES = (
    "制造业", "农、林、牧、渔业", "采矿业", "电力、热力、燃气及水生产和供应业", "建筑业",
    "批发和零售业", "交通运输、仓储和邮政业", "住宿和餐饮业", "信息传输、软件和信息技术服务业",
    "金融业", "房地产业", "租赁和商务服务业", "科学研究和技术服务业", "水利、环境和公共设施管理业",
    "居民服务、修理和其他服务业", "教育", "卫生和社会工作", "文化、体育和娱乐业", "综合",
)
PAGE_COLUMNS = {
    "sh": {"SHZB", "SHKCB"}, "shmb": {"SHZB"}, "shkcp": {"SHKCB"},
    "sz": {"SZZB", "SZCY"}, "szmb": {"SZZB"}, "szcy": {"SZCY"}, "bj": {"BJS"},
}
KNOWN_COLUMNS = {column for columns in PAGE_COLUMNS.values() for column in columns}
CATEGORIES = (
    "category_zj_szsh", "category_ndbg_szsh", "category_yjdbg_szsh", "category_dshgg_szsh",
    "category_gddh_szsh", "category_bcgz_szsh",
)


class Checkpoint:
    def __init__(self, legacy_path: Path):
        self.legacy_path = legacy_path
        self.path = legacy_path.with_suffix(".sqlite3")

    @contextmanager
    def open(self, start: date, end: date):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS progress (start text, end text, day text)")
            conn.execute("CREATE TABLE IF NOT EXISTS pages (key text PRIMARY KEY, total integer, items text)")
            conn.execute("CREATE TABLE IF NOT EXISTS differences (day text PRIMARY KEY, gap integer)")
            state = conn.execute("SELECT start, end, day FROM progress").fetchone()
            if self.legacy_path.exists() or state is None or state[:2] != (str(start), str(end)):
                # 旧 JSON 可能越过了一个“满页刚好结束”但漏数的日子，整段重新核对。
                with conn:
                    conn.execute("DELETE FROM pages")
                    conn.execute("DELETE FROM differences")
                    conn.execute("DELETE FROM progress")
                    conn.execute("INSERT INTO progress VALUES (?, ?, ?)", (str(start), str(end), str(start)))
                self.legacy_path.unlink(missing_ok=True)
                day = start
            else:
                day = date.fromisoformat(state[2])
            if not start <= day <= end:
                raise ValueError("断点日期超出请求范围")
            yield conn, day


class CoverageError(ValueError):
    """响应无效或来源在扫描过程中变化，保留断点并在下次运行时重试。"""


def require_count(label: str, actual: int, expected: int):
    if actual != expected:
        difference = expected - actual
        direction = "缺" if difference > 0 else "多"
        raise CoverageError(f"{label}：应有 {expected} 条，实有 {actual} 条，{direction} {abs(difference)} 条")


def string_field(item: dict, key: str) -> str:
    value = item[key]
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"公告字段缺失或不是字符串：{key}")
    return value


def catalog_row(item: dict, calendar: TradingCalendar) -> dict:
    source_code = string_field(item, "secCode")
    code = security_code(source_code)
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
        "exchange": code[-2:] if code != source_code else None,
        "title": title,
        "topic": "share_buyback" if "回购" in title else "other",
        "official_url": official_url(item["adjunctUrl"]),
        "announcement_time_ms": millis,
        "announced_at": announced,
        "available_at": available_at(announced, calendar, code[-2:] if code != source_code else None),
        "local_path": None,
        "sha256": None,
    }


@dataclass
class StageStats:
    requests: int = 0
    received: int = 0
    added: int = 0
    cached: int = 0
    seconds: float = 0


class DayScan:
    def __init__(self, day, calendar, source, conn):
        self.day = day
        self.calendar = calendar
        self.source = source
        self.conn = conn
        self.by_plate = {plate: {} for plate in PLATES}
        self.stocks = defaultdict(set)
        self.stats = defaultdict(StageStats)
        self.started = monotonic()
        self.logical_requests = 0
        self.wire_start = getattr(source, "request_count", None)

    def report(self):
        for stage, stat in self.stats.items():
            print(f"{self.day} {stage} 请求 {stat.requests} 次，返回 {stat.received} 条，"
                  f"新增不同编号 {stat.added} 个，复用 {stat.cached} 页，耗时 {stat.seconds:.2f} 秒")
        if self.wire_start is not None:
            print(f"{self.day} 实际 HTTP 请求（含跳转与原件）{self.source.request_count - self.wire_start} 次")
        print(f"{self.day} 目录共请求 {self.logical_requests} 次，"
              f"当日处理耗时 {monotonic() - self.started:.2f} 秒", flush=True)

    def discard_branch(self, query):
        # 叶子计数漂移时只失效自身及其下层。其他行业、时段、板块的工作仍可复用。
        plates = {query.plate, *SUBPLATES.get(query.plate, ())}
        keys = []
        for (raw_key,) in self.conn.execute("SELECT key FROM pages"):
            plate, trade, category, *suffix = json.loads(raw_key)
            if plate not in plates or (query.trade and trade != query.trade):
                continue
            if query.category and category != query.category:
                continue
            if query.hours and list(query.hours) not in suffix:
                continue
            if query.stock and query.stock not in suffix:
                continue
            keys.append((raw_key,))
        with self.conn:
            self.conn.executemany("DELETE FROM pages WHERE key=?", keys)

    def page(self, query, number=1, order="asc", sort_name="code", *, target=None,
             refresh=False, accept_latest=False):
        if not 1 <= number <= MAX_PAGES:
            raise ValueError("目录页码越界")
        stage = query.stage
        stat = self.stats[f"{query.plate} {stage}"]
        start = monotonic()
        before = self.logical_requests
        try:
            return self.read_page(query, number, order, sort_name, target, refresh, accept_latest, stat)
        finally:
            stat.seconds += monotonic() - start
            if self.logical_requests != before and self.logical_requests % 100 == 0:
                known = sum(len(rows) for rows in self.by_plate.values())
                print(f"{self.day} {query.plate} {stage} 第 {number} 页，"
                      f"已请求 {self.logical_requests} 次，按板块累计取得 {known} 个编号，"
                      f"已用 {monotonic() - self.started:.2f} 秒", flush=True)

    def read_page(self, query, number, order, sort_name, target, refresh, accept_latest, stat):
        fields = [query.plate, query.trade, query.category, sort_name, order, number]
        options = {}
        if query.hours:
            fields.append(query.hours)
            options["hours"] = query.hours
        if query.stock:
            fields.extend(["stock", query.stock])
            options["stock"] = query.stock
        key = json.dumps(fields)
        cached = self.conn.execute("SELECT total, items FROM pages WHERE key=?", (key,)).fetchone()
        if cached and not refresh:
            total, items = cached[0], json.loads(cached[1])
            stat.cached += 1
        else:
            stat.requests += 1
            self.logical_requests += 1
            raw = self.source.fetch(self.day, number, plate=query.plate, trade=query.trade,
                                    category=query.category, order=order, sort_name=sort_name, **options)
            total = query_total(raw)
            items = raw["announcements"]
            if items is None and total == 0:
                items = []
            if not isinstance(items, list):
                raise CoverageError(f"{self.day} {query} 第 {number} 页缺少公告数组")
            stat.received += len(items)
        if not accept_latest and ((cached and total != cached[0]) or (target is not None and total != target)):
            self.discard_branch(query)
            expected = cached[0] if cached and total != cached[0] else target
            require_count(f"{self.day} {query} 来源总数已变化", total, expected)
        try:
            expected_len = min(PAGE_SIZE, max(0, total - (number - 1) * PAGE_SIZE))
            require_count(f"{self.day} {query} 第 {number} 页条数不符", len(items), expected_len)
            ids = self.register(query, items, stat)
        except (KeyError, ValueError, TypeError, AttributeError):
            # 兼容旧版先缓存、后校验的页面，只重取有问题的一页。
            if cached and not refresh:
                with self.conn:
                    self.conn.execute("DELETE FROM pages WHERE key=?", (key,))
            raise
        if not cached or refresh:
            with self.conn:
                self.conn.execute("INSERT OR REPLACE INTO pages VALUES (?, ?, ?)",
                                  (key, total, json.dumps(items, ensure_ascii=False)))
        return total, ids

    def register(self, query, items, stat):
        plate_rows = self.by_plate[query.plate[:2]]
        before = len(plate_rows)
        ids = []
        for item in items:
            column = item.get("pageColumn")
            # 子板块标签会互相串（2025-04-23 深市主板查询带回过创业板公告），
            # 完整性按交易所核对，这里只拦跨交易所的串板。
            if column in KNOWN_COLUMNS and column not in PAGE_COLUMNS[query.plate[:2]]:
                raise CoverageError(f"{self.day} {query.plate} 返回其他板块 {column} 的公告")
            try:
                row = catalog_row(item, self.calendar)
            except (KeyError, ValueError) as exc:
                raise CoverageError(f"{self.day} 公告字段无效：{exc}") from exc
            if row["announced_at"].date() != self.day:
                raise CoverageError(f"{self.day} {query} 返回跨日公告 {row['announcement_id']}")
            aid = row["announcement_id"]
            org = item.get("orgId")
            if isinstance(org, str) and org and "," not in org:
                self.stocks[aid].add(f"{item['secCode']},{org}")
            row["catalog_plate"] = query.plate[:2]
            plate_rows.setdefault(aid, row)
            ids.append(aid)
        stat.added += len(plate_rows) - before
        return ids

    def ends(self, query, total, ids):
        # 按代码排序，倒序仅取剩余的页；两段交界同一代码内的顺序可能轮换。
        pages = (total + PAGE_SIZE - 1) // PAGE_SIZE
        asc = min(pages, MAX_PAGES)
        desc = min(pages - asc, MAX_PAGES)
        if len(ids) == total:
            return
        overlaps = []
        candidates = set()
        seen = set()
        for order, count in (("asc", asc), ("desc", desc)):
            for number in range(1, count + 1):
                _, batch = self.page(query, number, order, target=total)
                duplicate = seen.intersection(batch)
                seen.update(batch)
                if len(set(batch)) != len(batch):
                    duplicate.update(aid for aid in batch if batch.count(aid) > 1)
                if duplicate:
                    overlaps.append((order, number))
                    candidates.update(duplicate)
                if desc and number == count:
                    candidates.update(batch)
                ids.update(batch)
        # 代码相同的多份公告可能横跨接缝。用来源自带的机构编号只查这些证券。
        if len(ids) < total and pages <= 2 * MAX_PAGES and not query.stock:
            stocks = {stock for aid in candidates for stock in self.stocks[aid]}
            for stock in sorted(stocks):
                child = replace(query, stock=stock)
                size, first = self.page(child)
                ids.update(first)
                if 0 < size < total and size <= 2 * MAX_PAGES * PAGE_SIZE:
                    more = set(first)
                    self.ends(child, size, more)
                    ids.update(more)
                if len(ids) >= total:
                    return
        # 只在观察到缺号时补查出现重复的位置，以及正倒序接缝的相邻页。
        if len(ids) < total:
            for number in range(desc + 1, min(desc + 2, MAX_PAGES, pages) + 1):
                if len(ids) >= total:
                    return
                ids.update(self.page(query, number, "desc", target=total)[1])
            for order, number in overlaps:
                opposite = "desc" if order == "asc" else "asc"
                mirror = pages + 1 - number
                for other in range(max(1, mirror - 1), min(pages, MAX_PAGES, mirror + 1) + 1):
                    if len(ids) >= total:
                        return
                    ids.update(self.page(query, other, opposite, target=total)[1])

    def groups(self, query):
        if query.plate in SUBPLATES and not query.trade and not query.category and not query.hours:
            yield [Query(plate) for plate in SUBPLATES[query.plate]]
        if not query.trade and not query.category and not query.hours:
            yield [replace(query, trade=trade) for trade in TRADES]
        if not query.hours and not query.category:
            yield [replace(query, hours=hours) for hours in
                   (("00:00:00", "11:59:59"), ("12:00:00", "23:59:59"))]

    def supplement(self, query, total, ids, covered=()):
        # 正常路径无需这些请求。残差先试另一排序，再取剩余筛选的两端；
        # 遇到能带回新编号的小组才继续翻页，不把完整的父树重新抓一遍。
        for order in ("asc", "desc"):
            if len(ids) >= total:
                return
            ids.update(self.page(query, order=order, sort_name="time", target=total)[1])
        groups = list(self.groups(query))
        if not query.category:
            groups.append([replace(query, category=tag) for tag in CATEGORIES])
        for children in groups:
            for child in children:
                if len(ids) >= total:
                    return
                if child in covered:
                    continue
                before = len(ids)
                size, items = self.page(child)
                ids.update(items)
                if PAGE_SIZE < size < total:
                    ids.update(self.page(child, order="desc", target=size)[1])
                    if before < len(ids) < total and size <= 2 * MAX_PAGES * PAGE_SIZE:
                        more = set(items)
                        self.ends(child, size, more)
                        ids.update(more)

    def collect(self, query, total, first):
        ids = set(first)
        cap = MAX_PAGES * PAGE_SIZE
        if total <= 2 * cap:
            self.ends(query, total, ids)
            if len(ids) < total:
                self.supplement(query, total, ids)
            return ids

        # 先取分组首页核对合计。可完整划分时只翻各子查询，直接跳过父查询的两百页。
        incomplete = []
        for children in self.groups(query):
            probes = [(child, *self.page(child)) for child in children]
            # 即使一组划分不完整，其首页仍是父查询下确实见到的公告。
            for _, _, items in probes:
                ids.update(items)
            smaller = [entry for entry in probes if 0 < entry[1] < total]
            if smaller and sum(entry[1] for entry in probes) == total:
                for child, size, items in smaller:
                    ids.update(self.collect(child, size, items))
                if len(ids) < total:
                    self.supplement(query, total, ids, covered=children)
                return ids
            incomplete.extend(smaller)

        # 没有足额分组时，用可取得的两端、有效子集及有重叠的公告分类补齐。
        self.ends(query, total, ids)
        for child, size, items in incomplete:
            if len(ids) >= total:
                return ids
            ids.update(self.collect(child, size, items))
        if not query.category:
            for category in CATEGORIES:
                if len(ids) >= total:
                    break
                child = replace(query, category=category)
                size, items = self.page(child)
                ids.update(items)
                if 0 < size < total:
                    ids.update(self.collect(child, size, items))
        return ids

    def rows(self):
        totals = {}
        for plate in PLATES:
            query = Query(plate)
            total, first = self.page(query, refresh=True)
            totals[plate] = total
            self.collect(query, total, first)
        for plate, total in totals.items():
            latest, _ = self.page(Query(plate), refresh=True, accept_latest=True)
            if latest != total:
                print(f"{self.day} {plate} 收尾总数从 {total} 变为 {latest}，按最新总数核对")
                totals[plate] = latest
        rows = {}
        plate_ids = {}
        for plate, found in self.by_plate.items():
            # 跨板块同一编号只计首次归属，与公告登记表主键一致。
            plate_ids[plate] = found.keys() - rows.keys()
            for aid, row in found.items():
                rows.setdefault(aid, row)
        return rows, totals, plate_ids


def commit_rows(rows, pdf, data_dir, source, store):
    selected = [
        row for row in rows if pdf == "all" or (pdf == "buyback" and row["topic"] == "share_buyback")
    ]
    if selected:
        prior = store.archives([row["announcement_id"] for row in selected])
        with open_pdf_root() as root_fd:
            for row in selected:
                year = row["announced_at"].year
                saved = prior.get(row["announcement_id"])
                if saved is None or not valid_archive(root_fd, saved, year):
                    if saved and (data_dir / "pdfs" / f"{saved.sha256}.pdf").is_file():
                        raise ValueError(f"请先将旧原件移到外置盘 {year}/{saved.sha256}.pdf")
                    saved = source.archive(
                        row["official_url"], root_fd, year, saved.sha256 if saved else None
                    )
                row.update(local_path=saved.local_path, sha256=saved.sha256)
    store.commit_page(rows)


def run(start: date, end: date, pdf: str, data_dir: Path, calendar, source, store, checkpoint):
    if start > end or start < calendar.start or end > calendar.end:
        raise ValueError("采集范围无效或超出交易日历覆盖范围")
    if pdf not in ("none", "buyback", "all"):
        raise ValueError("未知 PDF 归档模式")

    batches = 0
    with checkpoint.open(start, end) as (conn, day):
        while True:
            scan = DayScan(day, calendar, source, conn)
            try:
                rows, totals, plate_ids = scan.rows()
                write_start = monotonic()
                for batch in batched(rows.values(), PAGE_SIZE):
                    commit_rows(batch, pdf, data_dir, source, store)
                    batches += 1
                audit_start = monotonic()
                differences = store.finish_day(day, totals, plate_ids)
                print(f"{day} 登记 {len(rows)} 个编号耗时 {audit_start - write_start:.2f} 秒，"
                      f"核对并写审计耗时 {monotonic() - audit_start:.2f} 秒")
            finally:
                scan.report()
            for plate, gap in differences.items():
                if gap:
                    print(f"{day} {plate} 应有 {totals[plate]} 条，实有 {totals[plate] - gap} 条，"
                          f"差额 {gap} 条，已记审计", flush=True)
            with conn:
                conn.execute("INSERT OR REPLACE INTO differences VALUES (?, ?)",
                             (str(day), sum(abs(n) for n in differences.values())))
                if day == end:
                    break
                day += timedelta(days=1)
                conn.execute("DELETE FROM pages")
                conn.execute("UPDATE progress SET day=?", (str(day),))
        days, gap = conn.execute(
            "SELECT count(*), coalesce(sum(gap), 0) FROM differences WHERE gap != 0"
        ).fetchone()
    print(f"本段有差额 {days} 天，各板块绝对差额合计 {gap} 条", flush=True)
    checkpoint.path.unlink()
    return batches
