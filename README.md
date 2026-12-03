# Small Wallet API

A small, zero-dependency HTTP wallet service written in Python (standard library + SQLite). Accounts hold integer balances in **paise**, transfers are atomic and cannot take a balance below zero, and both idempotency keys and balances persist across restarts.

## Run in One Command

Requires **Python 3.8+** (no third-party packages needed):

```bash
python3 -m wallet
```

The server listens on `http://127.0.0.1:8000` by default and persists state to `wallet.db`.

Optional flags / environment variables:

```bash
python3 -m wallet --host 0.0.0.0 --port 8080 --db data/wallet.db
# or via env: WALLET_HOST, WALLET_PORT (or PORT), WALLET_DB_PATH
```

## Run Tests

```bash
python3 -m unittest discover -s tests -v
```

Test coverage includes:
- **Core (`tests/test_wallet_api.py`)**: account creation, deposits in paise, reading balances, valid transfers, insufficient-funds refusals, exact-to-zero boundary transfers, and strict input validation (rejecting floats, booleans, negatives, zero, self-transfers, unknown fields, and malformed JSON).
- **Idempotency (`tests/test_idempotency.py`)**: `Idempotency-Key` deduplication across deposits/transfers, canonical payload matching, `409 Conflict` when reusing a key with different parameters or routes, and concurrent duplicate requests.
- **Concurrency (`tests/test_concurrency.py`)**: 16 concurrent worker threads firing 250 transfers simultaneously, asserting non-negative balances, exact conservation of total paise, and SQLite ledger balance invariants.
- **Persistence (`tests/test_persistence.py`)**: real subprocess `SIGTERM` shutdown and restart against the same SQLite file, confirming balances and `Idempotency-Key` records survive restarts.

## API Quickstart

### 1. Create two accounts

```bash
curl -s -X POST http://127.0.0.1:8000/accounts \
  -H 'Content-Type: application/json' \
  -d '{"name":"Alice"}'

curl -s -X POST http://127.0.0.1:8000/accounts \
  -H 'Content-Type: application/json' \
  -d '{"name":"Bob"}'
```

### 2. Deposit paise into an account

```bash
curl -s -X POST http://127.0.0.1:8000/accounts/<ALICE_ID>/deposits \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: dep-alice-1' \
  -d '{"amount_paise":10000}'
```

### 3. Transfer between two accounts

```bash
curl -s -X POST http://127.0.0.1:8000/transfers \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: xfer-1' \
  -d '{"from_account_id":"<ALICE_ID>","to_account_id":"<BOB_ID>","amount_paise":3500}'
```

Sending the exact same `POST /transfers` request with `Idempotency-Key: xfer-1` a second time replays the original `201` response without moving money twice. Reusing `xfer-1` with a different payload returns `409 idempotency_conflict`.

Attempting to transfer more than `from_account_id` holds returns `409 insufficient_funds` and leaves both accounts untouched.

### 4. Read an account balance

```bash
curl -s http://127.0.0.1:8000/accounts/<ALICE_ID>
```

## Design Notes

- **Integer paise & overflow protection**: All money is represented strictly as positive integers in paise (`bool` and `float` are rejected), bounded to SQLite's signed 64-bit integer range.
- **Double-entry ledger + materialized balance**: Every deposit and transfer writes to `transactions` and `ledger_entries` (where transfers write balanced `-amount_paise` and `+amount_paise` entries) alongside a `CHECK (balance_paise >= 0)` constraint on `accounts`.
- **Atomic idempotency**: `idempotency_keys` rows are inserted in the same `BEGIN IMMEDIATE` SQLite transaction as the balance mutation and ledger write, eliminating race windows between executing a transfer and recording its key.

## What I'd Change Next

1. **Move from SQLite to PostgreSQL with canonical row locking**: SQLite serializes all writes behind a single database-level lock (`BEGIN IMMEDIATE`), which is ideal for a small single-node service but bottlenecks multi-account throughput. In production, I would use PostgreSQL with `SELECT ... FOR UPDATE` ordered deterministically by `account_id` (avoiding deadlocks while allowing non-overlapping account pairs to transfer in parallel) and put the service behind an ASGI server (e.g., FastAPI/Uvicorn or Go `net/http`) instead of Python's `ThreadingHTTPServer`.
2. **Idempotency key lifecycle & in-flight state**: Currently keys live forever in `idempotency_keys` and only successful (`201`) mutations are cached. I would add a TTL/cleanup job and explicitly store deterministic refusal responses (`409 insufficient_funds`) when appropriate so stale retries cannot execute later if the account is subsequently funded.
# Wallet-Assessment
