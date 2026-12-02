"""Small wallet API package."""

from wallet.db import Database
from wallet.models import (
    Account,
    AccountNotFoundError,
    BalanceOverflowError,
    DepositResult,
    IdempotencyConflictError,
    InsufficientFundsError,
    NotFoundError,
    TransferResult,
    ValidationError,
    WalletError,
)
from wallet.service import WalletService

__all__ = [
    "Account",
    "AccountNotFoundError",
    "BalanceOverflowError",
    "Database",
    "DepositResult",
    "IdempotencyConflictError",
    "InsufficientFundsError",
    "NotFoundError",
    "TransferResult",
    "ValidationError",
    "WalletError",
    "WalletService",
]
