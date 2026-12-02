"""Shared HTTP client and server fixture helpers for wallet tests."""

from __future__ import annotations

import http.client
import json
import os
import tempfile
import threading
from typing import Any, Dict, Optional, Tuple
import unittest

from wallet.server import WalletHTTPServer, create_server


def request_json(
    host: str,
    port: int,
    method: str,
    path: str,
    *,
    body: Optional[Any] = None,
    raw_body: Optional[bytes] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 10.0,
) -> Tuple[int, Dict[str, Any]]:
    """Send an HTTP request and parse its JSON response body."""
    req_headers: Dict[str, str] = {}
    payload_bytes: Optional[bytes] = None

    if raw_body is not None:
        payload_bytes = raw_body
        req_headers["Content-Type"] = "application/json"
    elif body is not None:
        payload_bytes = json.dumps(body).encode("utf-8")
        req_headers["Content-Type"] = "application/json"

    if headers:
        req_headers.update(headers)

    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.request(method, path, body=payload_bytes, headers=req_headers)
        resp = conn.getresponse()
        raw_resp = resp.read().decode("utf-8")
        parsed = json.loads(raw_resp) if raw_resp else {}
        return resp.status, parsed
    finally:
        conn.close()


class WalletServerTestCase(unittest.TestCase):
    """Base test case running a real WalletHTTPServer against a temporary SQLite DB."""

    server: WalletHTTPServer
    host: str
    port: int

    def setUp(self) -> None:
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmp_dir.name, "test_wallet.db")
        self.server = create_server(db_path=self.db_path, host="127.0.0.1", port=0, quiet=True)
        self.host, self.port = self.server.server_address
        self._thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.02},
            daemon=True,
        )
        self._thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.server.service.db.close()
        self._thread.join(timeout=5.0)
        self._tmp_dir.cleanup()

    def request(
        self,
        method: str,
        path: str,
        *,
        body: Optional[Any] = None,
        raw_body: Optional[bytes] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> Tuple[int, Dict[str, Any]]:
        return request_json(
            self.host,
            self.port,
            method,
            path,
            body=body,
            raw_body=raw_body,
            headers=headers,
        )

    def create_account(self, name: Optional[str] = None, *, idempotency_key: Optional[str] = None) -> str:
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key is not None else None
        body = {"name": name} if name is not None else {}
        status, data = self.request("POST", "/accounts", body=body, headers=headers)
        self.assertEqual(status, 201, msg=f"Unexpected status creating account: {data}")
        return data["id"]

    def deposit(self, account_id: str, amount_paise: int, *, idempotency_key: Optional[str] = None) -> Tuple[int, Dict[str, Any]]:
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key is not None else None
        return self.request(
            "POST",
            f"/accounts/{account_id}/deposits",
            body={"amount_paise": amount_paise},
            headers=headers,
        )

    def get_balance(self, account_id: str) -> int:
        status, data = self.request("GET", f"/accounts/{account_id}")
        self.assertEqual(status, 200, msg=f"Unexpected status reading account: {data}")
        return int(data["balance_paise"])
