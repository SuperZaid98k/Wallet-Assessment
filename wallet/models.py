"""Domain models and error types for the wallet service."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Optional

# SQLite INTEGER is signed 64-bit; staying within this bound avoids silent REAL promotion.
MAX_PAISE = (1 << 63) - 1


class WalletError(Exception):
    """Base error raised for expected API and domain failures."""

    status_code: int = 400
    code: str = "wallet_error"

    def __init__(self, message: str, *, code: Optional[str] = None, status_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        if status_code is not None:
            self.status_code = status_code

    def to_error_payload(self) -> Dict[str, Any]:
        return {
            "error": {
                "code": self.code,
                "message": self.message,
            }
        }


class ValidationError(WalletError):
    status_code = 400
    code = "validation_error"


class NotFoundError(WalletError):
    status_code = 404
    code = "not_found"


class AccountNotFoundError(NotFoundError):
    status_code = 404
    code = "account_not_found"


class InsufficientFundsError(WalletError):
    status_code = 409
    code = "insufficient_funds"


class IdempotencyConflictError(WalletError):
    status_code = 409
    code = "idempotency_conflict"


class BalanceOverflowError(WalletError):
    status_code = 400
    code = "balance_overflow"


@dataclass(frozen=True)
class Account:
    id: str
    name: Optional[str]
    balance_paise: int
    created_at: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "balance_paise": self.balance_paise,
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class DepositResult:
    transaction_id: str
    account_id: str
    amount_paise: int
    balance_paise: int
    created_at: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "transaction_id": self.transaction_id,
            "type": "deposit",
            "account_id": self.account_id,
            "amount_paise": self.amount_paise,
            "balance_paise": self.balance_paise,
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class TransferResult:
    transfer_id: str
    from_account_id: str
    to_account_id: str
    amount_paise: int
    from_balance_paise: int
    to_balance_paise: int
    created_at: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "transfer_id": self.transfer_id,
            "type": "transfer",
            "from_account_id": self.from_account_id,
            "to_account_id": self.to_account_id,
            "amount_paise": self.amount_paise,
            "from_balance_paise": self.from_balance_paise,
            "to_balance_paise": self.to_balance_paise,
            "created_at": self.created_at,
        }
