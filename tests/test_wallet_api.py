"""Core wallet API tests: account creation, deposits, transfers, refusals, and validation."""

from __future__ import annotations

import unittest

from tests.helpers import WalletServerTestCase
from wallet.models import MAX_PAISE


class TestWalletCoreAPI(WalletServerTestCase):
    def test_health_endpoint(self) -> None:
        status, data = self.request("GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(data, {"status": "ok"})

    def test_create_deposit_and_read_balance(self) -> None:
        status, created = self.request("POST", "/accounts", body={"name": "Alice"})
        self.assertEqual(status, 201)
        self.assertTrue(created["id"].startswith("acc_"))
        self.assertEqual(created["name"], "Alice")
        self.assertEqual(created["balance_paise"], 0)

        # Deposit 150.25 INR = 15025 paise
        status, dep = self.deposit(created["id"], 15025)
        self.assertEqual(status, 201)
        self.assertEqual(dep["type"], "deposit")
        self.assertEqual(dep["amount_paise"], 15025)
        self.assertEqual(dep["balance_paise"], 15025)

        status, fetched = self.request("GET", f"/accounts/{created['id']}")
        self.assertEqual(status, 200)
        self.assertEqual(fetched["balance_paise"], 15025)

    def test_create_account_with_empty_body(self) -> None:
        status, created = self.request("POST", "/accounts")
        self.assertEqual(status, 201)
        self.assertIsNone(created["name"])
        self.assertEqual(created["balance_paise"], 0)

    def test_transfer_succeeds_and_updates_both_balances(self) -> None:
        alice_id = self.create_account("Alice")
        bob_id = self.create_account("Bob")

        dep_status, _ = self.deposit(alice_id, 10000)
        self.assertEqual(dep_status, 201)

        status, transfer = self.request(
            "POST",
            "/transfers",
            body={
                "from_account_id": alice_id,
                "to_account_id": bob_id,
                "amount_paise": 3750,
            },
        )
        self.assertEqual(status, 201)
        self.assertTrue(transfer["transfer_id"].startswith("txn_"))
        self.assertEqual(transfer["from_account_id"], alice_id)
        self.assertEqual(transfer["to_account_id"], bob_id)
        self.assertEqual(transfer["amount_paise"], 3750)
        self.assertEqual(transfer["from_balance_paise"], 6250)
        self.assertEqual(transfer["to_balance_paise"], 3750)

        self.assertEqual(self.get_balance(alice_id), 6250)
        self.assertEqual(self.get_balance(bob_id), 3750)

    def test_transfer_exact_balance_to_zero_succeeds(self) -> None:
        alice_id = self.create_account("Alice")
        bob_id = self.create_account("Bob")
        self.deposit(alice_id, 500)

        status, transfer = self.request(
            "POST",
            "/transfers",
            body={
                "from_account_id": alice_id,
                "to_account_id": bob_id,
                "amount_paise": 500,
            },
        )
        self.assertEqual(status, 201)
        self.assertEqual(transfer["from_balance_paise"], 0)
        self.assertEqual(transfer["to_balance_paise"], 500)
        self.assertEqual(self.get_balance(alice_id), 0)
        self.assertEqual(self.get_balance(bob_id), 500)

    def test_transfer_refused_when_insufficient_funds(self) -> None:
        alice_id = self.create_account("Alice")
        bob_id = self.create_account("Bob")
        self.deposit(alice_id, 1000)
        self.deposit(bob_id, 250)

        status, err = self.request(
            "POST",
            "/transfers",
            body={
                "from_account_id": alice_id,
                "to_account_id": bob_id,
                "amount_paise": 1001,
            },
        )
        self.assertEqual(status, 409)
        self.assertEqual(err["error"]["code"], "insufficient_funds")

        # Balances must remain untouched after refusal.
        self.assertEqual(self.get_balance(alice_id), 1000)
        self.assertEqual(self.get_balance(bob_id), 250)

    def test_transfer_validation_and_error_cases(self) -> None:
        alice_id = self.create_account("Alice")
        bob_id = self.create_account("Bob")
        self.deposit(alice_id, 5000)

        invalid_amounts = [0, -100, 12.5, "100", True, False, None]
        for bad_amount in invalid_amounts:
            status, err = self.request(
                "POST",
                "/transfers",
                body={
                    "from_account_id": alice_id,
                    "to_account_id": bob_id,
                    "amount_paise": bad_amount,
                },
            )
            self.assertEqual(status, 400, msg=f"Expected 400 for amount={bad_amount!r}, got {err}")
            self.assertEqual(err["error"]["code"], "validation_error")

        # Self-transfer refused
        status, err = self.request(
            "POST",
            "/transfers",
            body={
                "from_account_id": alice_id,
                "to_account_id": alice_id,
                "amount_paise": 100,
            },
        )
        self.assertEqual(status, 400)
        self.assertEqual(err["error"]["code"], "validation_error")

        # Non-existent accounts
        status, err = self.request(
            "POST",
            "/transfers",
            body={
                "from_account_id": "acc_missing",
                "to_account_id": bob_id,
                "amount_paise": 100,
            },
        )
        self.assertEqual(status, 404)
        self.assertEqual(err["error"]["code"], "account_not_found")

        # Malformed JSON & unknown fields
        status, err = self.request("POST", "/transfers", raw_body=b"{not json")
        self.assertEqual(status, 400)

        status, err = self.request(
            "POST",
            "/transfers",
            body={
                "from_account_id": alice_id,
                "to_account_id": bob_id,
                "amount_paise": 100,
                "unexpected": 1,
            },
        )
        self.assertEqual(status, 400)

        # Wrong method & unknown route
        status, _ = self.request("GET", "/transfers")
        self.assertEqual(status, 405)

        status, _ = self.request("GET", "/unknown")
        self.assertEqual(status, 404)

        # Balance never changed across all failed attempts
        self.assertEqual(self.get_balance(alice_id), 5000)
        self.assertEqual(self.get_balance(bob_id), 0)

    def test_account_and_deposit_edge_cases(self) -> None:
        # Invalid names
        for bad_name in ("", "   ", 123):
            status, err = self.request("POST", "/accounts", body={"name": bad_name})
            self.assertEqual(status, 400)
            self.assertEqual(err["error"]["code"], "validation_error")

        # Missing account reads and deposits
        status, err = self.request("GET", "/accounts/acc_does_not_exist")
        self.assertEqual(status, 404)
        self.assertEqual(err["error"]["code"], "account_not_found")

        status, err = self.deposit("acc_does_not_exist", 500)
        self.assertEqual(status, 404)
        self.assertEqual(err["error"]["code"], "account_not_found")

        # Overflow protection beyond signed 64-bit SQLite integer
        alice_id = self.create_account("Alice")
        status, _ = self.deposit(alice_id, MAX_PAISE)
        self.assertEqual(status, 201)

        status, err = self.deposit(alice_id, 1)
        self.assertEqual(status, 400)
        self.assertEqual(err["error"]["code"], "balance_overflow")
        self.assertEqual(self.get_balance(alice_id), MAX_PAISE)


if __name__ == "__main__":
    unittest.main()
