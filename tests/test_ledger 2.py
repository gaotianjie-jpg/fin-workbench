from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from unittest import TestCase

from backend.ledger import GENESIS_HASH, LedgerEntry, compute_hash, first_broken_row


class LedgerTests(TestCase):
    def setUp(self):
        self.rows = []
        previous = GENESIS_HASH
        for number in range(1, 5):
            row = LedgerEntry(
                id=number,
                event_id=11,
                registered_at=datetime(2025, 4, number, 8, tzinfo=UTC),
                target="跑赢行业:甲",
                horizon_days=20,
                probability=Decimal("0.5500"),
                model_version="示例模型",
                previous_hash=previous,
                row_hash="",
            )
            previous = compute_hash(row)
            self.rows.append(replace(row, row_hash=previous))

    def test_valid_chain(self):
        self.assertIsNone(first_broken_row(self.rows))
        self.assertIsNone(first_broken_row([]))

    def test_modified_row_breaks_trusted_prefix(self):
        self.rows[1] = replace(self.rows[1], probability=Decimal("0.60"))
        self.assertEqual(first_broken_row(self.rows), 2)

    def test_resealed_row_breaks_next_link(self):
        changed = replace(self.rows[1], target="另一个目标")
        self.rows[1] = replace(changed, row_hash=compute_hash(changed))
        self.assertEqual(first_broken_row(self.rows), 3)

    def test_missing_row(self):
        del self.rows[2]
        self.assertEqual(first_broken_row(self.rows), 3)

    def test_equivalent_timezone_and_decimal(self):
        row = self.rows[0]
        shanghai = row.registered_at.astimezone(timezone(timedelta(hours=8)))
        same = replace(row, probability=Decimal("0.55"), registered_at=shanghai)
        self.assertEqual(compute_hash(same), row.row_hash)
