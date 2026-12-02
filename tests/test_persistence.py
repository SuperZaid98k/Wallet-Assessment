"""Stretch test verifying accounts, balances, and idempotency keys survive server restarts."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest

from tests.helpers import request_json


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for_health(host: str, port: int, proc: subprocess.Popen, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            stderr = proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else ""
            raise RuntimeError(f"Server exited prematurely with code {proc.returncode}: {stderr}")
        try:
            status, data = request_json(host, port, "GET", "/health", timeout=1.0)
            if status == 200 and data.get("status") == "ok":
                return
        except OSError:
            time.sleep(0.05)
    raise TimeoutError(f"Server at {host}:{port} did not become healthy within {timeout}s")


class TestWalletPersistence(unittest.TestCase):
    def test_balances_and_idempotency_survive_process_restart(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            db_path = os.path.join(tmp_dir, "persistent_wallet.db")
            host = "127.0.0.1"
            port1 = _find_free_port()

            proc1 = subprocess.Popen(
                [sys.executable, "-m", "wallet", "--host", host, "--port", str(port1), "--db", db_path],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            try:
                _wait_for_health(host, port1, proc1)

                s1, a1 = request_json(host, port1, "POST", "/accounts", body={"name": "Alice"})
                s2, a2 = request_json(host, port1, "POST", "/accounts", body={"name": "Bob"})
                self.assertEqual((s1, s2), (201, 201))
                alice_id = a1["id"]
                bob_id = a2["id"]

                dep_status, _ = request_json(
                    host,
                    port1,
                    "POST",
                    f"/accounts/{alice_id}/deposits",
                    body={"amount_paise": 50000},
                )
                self.assertEqual(dep_status, 201)

                xfer_status, first_xfer = request_json(
                    host,
                    port1,
                    "POST",
                    "/transfers",
                    body={
                        "from_account_id": alice_id,
                        "to_account_id": bob_id,
                        "amount_paise": 12500,
                    },
                    headers={"Idempotency-Key": "persist-xfer-1"},
                )
                self.assertEqual(xfer_status, 201)
            finally:
                proc1.terminate()
                proc1.wait(timeout=5)
                if proc1.stdout:
                    proc1.stdout.close()
                if proc1.stderr:
                    proc1.stderr.close()

            # Start a brand-new server process pointing to the same SQLite DB file.
            port2 = _find_free_port()
            proc2 = subprocess.Popen(
                [sys.executable, "-m", "wallet", "--host", host, "--port", str(port2), "--db", db_path],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            try:
                _wait_for_health(host, port2, proc2)

                s_alice, alice_after = request_json(host, port2, "GET", f"/accounts/{alice_id}")
                s_bob, bob_after = request_json(host, port2, "GET", f"/accounts/{bob_id}")
                self.assertEqual(s_alice, 200)
                self.assertEqual(s_bob, 200)
                self.assertEqual(alice_after["balance_paise"], 37500)
                self.assertEqual(bob_after["balance_paise"], 12500)

                # Replaying the pre-restart idempotency key must not double-transfer.
                replay_status, replay_xfer = request_json(
                    host,
                    port2,
                    "POST",
                    "/transfers",
                    body={
                        "from_account_id": alice_id,
                        "to_account_id": bob_id,
                        "amount_paise": 12500,
                    },
                    headers={"Idempotency-Key": "persist-xfer-1"},
                )
                self.assertEqual(replay_status, 201)
                self.assertEqual(replay_xfer, first_xfer)

                _, alice_final = request_json(host, port2, "GET", f"/accounts/{alice_id}")
                _, bob_final = request_json(host, port2, "GET", f"/accounts/{bob_id}")
                self.assertEqual(alice_final["balance_paise"], 37500)
                self.assertEqual(bob_final["balance_paise"], 12500)
            finally:
                proc2.terminate()
                proc2.wait(timeout=5)
                if proc2.stdout:
                    proc2.stdout.close()
                if proc2.stderr:
                    proc2.stderr.close()


if __name__ == "__main__":
    unittest.main()
