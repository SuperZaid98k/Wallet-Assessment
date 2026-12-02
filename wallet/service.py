"""Core wallet business logic, ledger writes, and idempotency handling."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import sqlite3
from typing import Any, Callable, Dict, Optional, Tuple
import uuid

from wallet.db import Database
from wallet.models import (
    MAX_PAISE,
    Account,
    AccountNotFoundError,
    BalanceOverflowError,
    DepositResult,
    IdempotencyConflictError,
    InsufficientFundsError,
    TransferResult,
    ValidationError,
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def _validate_positive_paise(amount: Any, field_name: str = "amount_paise") -> int:
    # In Python bool is a subclass of int, so reject booleans explicitly.
    if isinstance(amount, bool) or not isinstance(amount, int):
        raise ValidationError(f"Field '{field_name}' must be a positive integer in paise")
    if amount <= 0:
        raise ValidationError(f"Field '{field_name}' must be greater than zero")
    if amount > MAX_PAISE:
        raise ValidationError(f"Field '{field_name}' exceeds maximum supported paise ({MAX_PAISE})")
    return amount


def _validate_non_empty_id(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"Field '{field_name}' must be a non-empty string")
    return value.strip()


def _validate_optional_name(name: Any) -> Optional[str]:
    if name is None:
        return None
    if not isinstance(name, str):
        raise ValidationError("Field 'name' must be a string")
    cleaned = name.strip()
    if not cleaned:
        raise ValidationError("Field 'name' cannot be empty or whitespace")
    if len(cleaned) > 120:
        raise ValidationError("Field 'name' must be 120 characters or fewer")
    return cleaned


def _validate_idempotency_key(key: Optional[str]) -> Optional[str]:
    if key is None:
        return None
    if not isinstance(key, str) or not key.strip():
        raise ValidationError("Header 'Idempotency-Key' must be a non-empty string")
    cleaned = key.strip()
    if len(cleaned) > 255:
        raise ValidationError("Header 'Idempotency-Key' must be 255 characters or fewer")
    return cleaned


def _compute_request_hash(method: str, path: str, payload: Dict[str, Any]) -> str:
    canonical = json.dumps(
        {"method": method, "path": path, "payload": payload},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _get_account_row(conn: sqlite3.Connection, account_id: str) -> sqlite3.Row:
    row = conn.execute(
        "SELECT id, name, balance_paise, created_at FROM accounts WHERE id = ?",
        (account_id,),
    ).fetchone()
    if row is None:
        raise AccountNotFoundError(f"Account '{account_id}' not found")
    return row


class WalletService:
    """Provides ACID account, deposit, and transfer operations backed by SQLite."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def _execute_idempotent_write(
        self,
        *,
        method: str,
        path: str,
        canonical_payload: Dict[str, Any],
        idempotency_key: Optional[str],
        status_code: int,
        operation: Callable[[sqlite3.Connection], Dict[str, Any]],
    ) -> Tuple[int, Dict[str, Any]]:
        clean_key = _validate_idempotency_key(idempotency_key)
        request_hash = _compute_request_hash(method, path, canonical_payload) if clean_key is not None else ""

        with self.db.write_transaction() as conn:
            if clean_key is not None:
                existing = conn.execute(
                    """
                    SELECT request_hash, status_code, response_body
                    FROM idempotency_keys
                    WHERE idempotency_key = ?
                    """,
                    (clean_key,),
                ).fetchone()
                if existing is not None:
                    if existing["request_hash"] != request_hash:
                        raise IdempotencyConflictError(
                            "Idempotency-Key was already used with a different request"
                        )
                    return int(existing["status_code"]), json.loads(existing["response_body"])

            body = operation(conn)

            if clean_key is not None:
                conn.execute(
                    """
                    INSERT INTO idempotency_keys (
                        idempotency_key, method, path, request_hash, status_code, response_body, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        clean_key,
                        method,
                        path,
                        request_hash,
                        status_code,
                        json.dumps(body, sort_keys=True, separators=(",", ":")),
                        _utc_now(),
                    ),
                )

            return status_code, body

    def create_account(
        self,
        name: Optional[str] = None,
        *,
        idempotency_key: Optional[str] = None,
    ) -> Account:
        """Create a new wallet account starting at 0 paise."""
        clean_name = _validate_optional_name(name)

        def _op(conn: sqlite3.Connection) -> Dict[str, Any]:
            account = Account(
                id=_new_id("acc"),
                name=clean_name,
                balance_paise=0,
                created_at=_utc_now(),
            )
            conn.execute(
                """
                INSERT INTO accounts (id, name, balance_paise, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (account.id, account.name, account.balance_paise, account.created_at),
            )
            return account.to_dict()

        _, payload = self._execute_idempotent_write(
            method="POST",
            path="/accounts",
            canonical_payload={"name": clean_name},
            idempotency_key=idempotency_key,
            status_code=201,
            operation=_op,
        )
        return Account(**payload)

    def get_account(self, account_id: str) -> Account:
        """Fetch an account and its current balance in paise."""
        clean_id = _validate_non_empty_id(account_id, "account_id")
        with self.db.read_connection() as conn:
            row = _get_account_row(conn, clean_id)
            return Account(
                id=row["id"],
                name=row["name"],
                balance_paise=int(row["balance_paise"]),
                created_at=row["created_at"],
            )

    def deposit(
        self,
        account_id: str,
        amount_paise: int,
        *,
        idempotency_key: Optional[str] = None,
    ) -> DepositResult:
        """Deposit a positive integer amount in paise into an existing account."""
        clean_id = _validate_non_empty_id(account_id, "account_id")
        clean_amount = _validate_positive_paise(amount_paise, "amount_paise")

        def _op(conn: sqlite3.Connection) -> Dict[str, Any]:
            row = _get_account_row(conn, clean_id)
            current_balance = int(row["balance_paise"])
            if current_balance > MAX_PAISE - clean_amount:
                raise BalanceOverflowError("Deposit would overflow maximum supported balance in paise")

            new_balance = current_balance + clean_amount
            now = _utc_now()
            txn_id = _new_id("txn")

            conn.execute(
                "UPDATE accounts SET balance_paise = ? WHERE id = ?",
                (new_balance, clean_id),
            )
            conn.execute(
                """
                INSERT INTO transactions (id, type, from_account_id, to_account_id, amount_paise, created_at)
                VALUES (?, 'deposit', NULL, ?, ?, ?)
                """,
                (txn_id, clean_id, clean_amount, now),
            )
            conn.execute(
                """
                INSERT INTO ledger_entries (id, transaction_id, account_id, delta_paise, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (_new_id("led"), txn_id, clean_id, clean_amount, now),
            )
            return DepositResult(
                transaction_id=txn_id,
                account_id=clean_id,
                amount_paise=clean_amount,
                balance_paise=new_balance,
                created_at=now,
            ).to_dict()

        _, payload = self._execute_idempotent_write(
            method="POST",
            path=f"/accounts/{clean_id}/deposits",
            canonical_payload={"account_id": clean_id, "amount_paise": clean_amount},
            idempotency_key=idempotency_key,
            status_code=201,
            operation=_op,
        )
        return DepositResult(
            transaction_id=payload["transaction_id"],
            account_id=payload["account_id"],
            amount_paise=payload["amount_paise"],
            balance_paise=payload["balance_paise"],
            created_at=payload["created_at"],
        )

    def transfer(
        self,
        from_account_id: str,
        to_account_id: str,
        amount_paise: int,
        *,
        idempotency_key: Optional[str] = None,
    ) -> TransferResult:
        """Atomically move paise between two distinct accounts without dropping below zero."""
        clean_from = _validate_non_empty_id(from_account_id, "from_account_id")
        clean_to = _validate_non_empty_id(to_account_id, "to_account_id")
        clean_amount = _validate_positive_paise(amount_paise, "amount_paise")

        if clean_from == clean_to:
            raise ValidationError("Cannot transfer between the same account")

        def _op(conn: sqlite3.Connection) -> Dict[str, Any]:
            from_row = _get_account_row(conn, clean_from)
            to_row = _get_account_row(conn, clean_to)

            from_balance = int(from_row["balance_paise"])
            to_balance = int(to_row["balance_paise"])

            if from_balance < clean_amount:
                raise InsufficientFundsError(
                    f"Account '{clean_from}' has balance {from_balance} paise, "
                    f"cannot transfer {clean_amount} paise"
                )
            if to_balance > MAX_PAISE - clean_amount:
                raise BalanceOverflowError("Transfer would overflow destination account balance in paise")

            cur = conn.execute(
                """
                UPDATE accounts
                SET balance_paise = balance_paise - ?
                WHERE id = ? AND balance_paise >= ?
                """,
                (clean_amount, clean_from, clean_amount),
            )
            if cur.rowcount != 1:
                raise InsufficientFundsError(
                    f"Account '{clean_from}' has insufficient funds for transfer of {clean_amount} paise"
                )

            conn.execute(
                "UPDATE accounts SET balance_paise = balance_paise + ? WHERE id = ?",
                (clean_amount, clean_to),
            )

            now = _utc_now()
            txn_id = _new_id("txn")
            conn.execute(
                """
                INSERT INTO transactions (id, type, from_account_id, to_account_id, amount_paise, created_at)
                VALUES (?, 'transfer', ?, ?, ?, ?)
                """,
                (txn_id, clean_from, clean_to, clean_amount, now),
            )
            conn.execute(
                """
                INSERT INTO ledger_entries (id, transaction_id, account_id, delta_paise, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (_new_id("led"), txn_id, clean_from, -clean_amount, now),
            )
            conn.execute(
                """
                INSERT INTO ledger_entries (id, transaction_id, account_id, delta_paise, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (_new_id("led"), txn_id, clean_to, clean_amount, now),
            )

            return TransferResult(
                transfer_id=txn_id,
                from_account_id=clean_from,
                to_account_id=clean_to,
                amount_paise=clean_amount,
                from_balance_paise=from_balance - clean_amount,
                to_balance_paise=to_balance + clean_amount,
                created_at=now,
            ).to_dict()

        _, payload = self._execute_idempotent_write(
            method="POST",
            path="/transfers",
            canonical_payload={
                "from_account_id": clean_from,
                "to_account_id": clean_to,
                "amount_paise": clean_amount,
            },
            idempotency_key=idempotency_key,
            status_code=201,
            operation=_op,
        )
        return TransferResult(
            transfer_id=payload["transfer_id"],
            from_account_id=payload["from_account_id"],
            to_account_id=payload["to_account_id"],
            amount_paise=payload["amount_paise"],
            from_balance_paise=payload["from_balance_paise"],
            to_balance_paise=payload["to_balance_paise"],
            created_at=payload["created_at"],
        )
