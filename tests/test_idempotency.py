"""Stretch tests for Idempotency-Key handling across deposits, transfers, and accounts."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import unittest

from tests.helpers import WalletServerTestCase


class TestWalletIdempotency(WalletServerTestCase):
    def test_duplicate_account_creation_with_same_idempotency_key(self) -> None:
        headers = {"Idempotency-Key": "create-acc-1"}
        status1, acc1 = self.request("POST", "/accounts", body={"name": "Alice"}, headers=headers)
        status2, acc2 = self.request("POST", "/accounts", body={"name": "Alice"}, headers=headers)

        self.assertEqual(status1, 201)
        self.assertEqual(status2, 201)
        self.assertEqual(acc1, acc2)

    def test_duplicate_deposit_with_same_idempotency_key_applies_once(self) -> None:
        alice_id = self.create_account("Alice")

        status1, body1 = self.deposit(alice_id, 5000, idempotency_key="dep-key-1")
        status2, body2 = self.deposit(alice_id, 5000, idempotency_key="dep-key-1")

        self.assertEqual(status1, 201)
        self.assertEqual(status2, 201)
        self.assertEqual(body1, body2)
        self.assertEqual(self.get_balance(alice_id), 5000)

    def test_duplicate_transfer_with_same_idempotency_key_transfers_once(self) -> None:
        alice_id = self.create_account("Alice")
        bob_id = self.create_account("Bob")
        self.deposit(alice_id, 10000)

        headers = {"Idempotency-Key": "xfer-key-1"}
        status1, body1 = self.request(
            "POST",
            "/transfers",
            body={"from_account_id": alice_id, "to_account_id": bob_id, "amount_paise": 2500},
            headers=headers,
        )
        # Reordered JSON keys with the same logical payload must also replay cleanly.
        status2, body2 = self.request(
            "POST",
            "/transfers",
            raw_body=(
                f'{{"amount_paise":2500,"to_account_id":"{bob_id}","from_account_id":"{alice_id}"}}'
            ).encode("utf-8"),
            headers={"idempotency-key": "xfer-key-1"},
        )

        self.assertEqual(status1, 201)
        self.assertEqual(status2, 201)
        self.assertEqual(body1, body2)
        self.assertEqual(self.get_balance(alice_id), 7500)
        self.assertEqual(self.get_balance(bob_id), 2500)

    def test_idempotency_key_conflict_on_different_payload_or_route(self) -> None:
        alice_id = self.create_account("Alice")
        bob_id = self.create_account("Bob")
        self.deposit(alice_id, 10000)

        status1, first = self.request(
            "POST",
            "/transfers",
            body={"from_account_id": alice_id, "to_account_id": bob_id, "amount_paise": 1000},
            headers={"Idempotency-Key": "shared-key"},
        )
        self.assertEqual(status1, 201)

        # Same key with different amount -> 409 conflict
        status2, conflict1 = self.request(
            "POST",
            "/transfers",
            body={"from_account_id": alice_id, "to_account_id": bob_id, "amount_paise": 2000},
            headers={"Idempotency-Key": "shared-key"},
        )
        self.assertEqual(status2, 409)
        self.assertEqual(conflict1["error"]["code"], "idempotency_conflict")

        # Same key on a different endpoint -> 409 conflict
        status3, conflict2 = self.deposit(alice_id, 1000, idempotency_key="shared-key")
        self.assertEqual(status3, 409)
        self.assertEqual(conflict2["error"]["code"], "idempotency_conflict")

        # Only the original 1000 paise transfer took effect
        self.assertEqual(self.get_balance(alice_id), 9000)
        self.assertEqual(self.get_balance(bob_id), 1000)
        self.assertEqual(first["amount_paise"], 1000)

    def test_concurrent_duplicate_transfers_with_same_key_apply_once(self) -> None:
        alice_id = self.create_account("Alice")
        bob_id = self.create_account("Bob")
        self.deposit(alice_id, 10000)

        def send_transfer() -> tuple:
            return self.request(
                "POST",
                "/transfers",
                body={
                    "from_account_id": alice_id,
                    "to_account_id": bob_id,
                    "amount_paise": 4000,
                },
                headers={"Idempotency-Key": "concurrent-xfer-1"},
            )

        with ThreadPoolExecutor(max_workers=12) as pool:
            results = list(pool.map(lambda _: send_transfer(), range(24)))

        statuses = [status for status, _ in results]
        transfer_ids = {body["transfer_id"] for _, body in results}
        self.assertTrue(all(s == 201 for s in statuses), msg=f"Unexpected statuses: {statuses}")
        self.assertEqual(len(transfer_ids), 1)
        self.assertEqual(self.get_balance(alice_id), 6000)
        self.assertEqual(self.get_balance(bob_id), 4000)

    def test_empty_idempotency_key_rejected(self) -> None:
        alice_id = self.create_account("Alice")
        status, err = self.deposit(alice_id, 100, idempotency_key="   ")
        self.assertEqual(status, 400)
        self.assertEqual(err["error"]["code"], "validation_error")


if __name__ == "__main__":
    unittest.main()
