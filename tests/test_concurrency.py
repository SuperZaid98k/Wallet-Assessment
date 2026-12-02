"""Stretch test verifying conservation of money under concurrent transfers."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import random
import sqlite3
import unittest

from tests.helpers import WalletServerTestCase


class TestWalletConcurrency(WalletServerTestCase):
    def test_concurrent_transfers_preserve_total_balance_and_never_go_negative(self) -> None:
        initial_per_account = 100_000
        account_ids = [self.create_account(f"User-{i}") for i in range(5)]
        for acc_id in account_ids:
            status, _ = self.deposit(acc_id, initial_per_account)
            self.assertEqual(status, 201)

        expected_total = initial_per_account * len(account_ids)

        rng = random.Random(42)
        jobs = []
        for _ in range(250):
            src, dst = rng.sample(account_ids, 2)
            # Mix normal amounts and large amounts that will hit insufficient_funds under contention.
            amount = rng.choice([500, 1_500, 5_000, 25_000, 60_000])
            jobs.append((src, dst, amount))

        def run_transfer(job: tuple) -> int:
            src, dst, amount = job
            status, body = self.request(
                "POST",
                "/transfers",
                body={
                    "from_account_id": src,
                    "to_account_id": dst,
                    "amount_paise": amount,
                },
            )
            if status not in (201, 409):
                raise AssertionError(f"Unexpected HTTP status {status}: {body}")
            return status

        with ThreadPoolExecutor(max_workers=16) as pool:
            statuses = list(pool.map(run_transfer, jobs))

        self.assertGreater(statuses.count(201), 0)

        balances = [self.get_balance(acc_id) for acc_id in account_ids]
        for balance in balances:
            self.assertGreaterEqual(balance, 0)
        self.assertEqual(sum(balances), expected_total)

        # Also verify the SQLite ledger invariant directly.
        conn = sqlite3.connect(self.db_path)
        try:
            ledger_rows = conn.execute(
                """
                SELECT account_id, COALESCE(SUM(delta_paise), 0)
                FROM ledger_entries
                GROUP BY account_id
                """
            ).fetchall()
            ledger_by_account = {acc_id: total for acc_id, total in ledger_rows}
            for acc_id, api_balance in zip(account_ids, balances):
                self.assertEqual(ledger_by_account.get(acc_id, 0), api_balance)

            unbalanced_transfers = conn.execute(
                """
                SELECT t.id
                FROM transactions t
                JOIN ledger_entries l ON l.transaction_id = t.id
                WHERE t.type = 'transfer'
                GROUP BY t.id
                HAVING SUM(l.delta_paise) != 0 OR COUNT(l.id) != 2
                """
            ).fetchall()
            self.assertEqual(unbalanced_transfers, [])
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
