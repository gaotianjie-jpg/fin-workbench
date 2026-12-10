"""预测账本的独立核验器。输入按库中 id 升序排列。"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from hashlib import sha256

GENESIS_HASH = "0" * 64


@dataclass(frozen=True)
class LedgerEntry:
    id: int
    event_id: int
    registered_at: datetime
    target: str
    horizon_days: int
    probability: Decimal
    model_version: str
    previous_hash: str
    row_hash: str


def compute_hash(entry: LedgerEntry) -> str:
    """原值先规范为文本，再逐字段写入 UTF-8 字节长度，以区分任意分隔符。"""
    if entry.registered_at.utcoffset() is None:
        raise ValueError("登记时间必须带时区")
    if not entry.probability.is_finite() or not 0 <= entry.probability <= 1:
        raise ValueError("概率必须在 0 到 1 之间")
    if len(entry.previous_hash) != 64 or any(c not in "0123456789abcdef" for c in entry.previous_hash):
        raise ValueError("前序校验码格式有误")
    utc = entry.registered_at.astimezone(UTC)
    timestamp = f"{utc.year:04d}-{utc:%m-%dT%H:%M:%S.%fZ}"
    probability = format(entry.probability, "f") if entry.probability else "0"
    if "." in probability:
        probability = probability.rstrip("0").rstrip(".")
    values = (
        str(entry.id), str(entry.event_id), timestamp, entry.target, str(entry.horizon_days),
        probability, entry.model_version,
    )
    digest = sha256(entry.previous_hash.encode("ascii"))
    for value in values:
        encoded = value.encode("utf-8")
        digest.update(f"{len(encoded)}:".encode("ascii"))
        digest.update(encoded)
    return digest.hexdigest()


def first_broken_row(entries: Iterable[LedgerEntry]) -> int | None:
    """返回首个失信位置（从 1 计），其后的记录全部失去可信前缀。"""
    previous = GENESIS_HASH
    for number, entry in enumerate(entries, start=1):
        if entry.id != number or entry.previous_hash != previous:
            return number
        try:
            digest = compute_hash(entry)
        except ValueError:
            return number
        if entry.row_hash != digest:
            return number
        previous = digest
    return None
