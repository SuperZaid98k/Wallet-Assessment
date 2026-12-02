"""CLI entry point for running the wallet HTTP service with one command."""

from __future__ import annotations

import argparse
import os
import signal
import sys
from typing import Optional, Sequence

from wallet.server import create_server


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the small wallet HTTP API.")
    parser.add_argument(
        "--host",
        default=os.environ.get("WALLET_HOST", "127.0.0.1"),
        help="Host interface to bind (default: 127.0.0.1 or $WALLET_HOST)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("WALLET_PORT", os.environ.get("PORT", "8000"))),
        help="Port to listen on (default: 8000 or $WALLET_PORT/$PORT)",
    )
    parser.add_argument(
        "--db",
        default=os.environ.get("WALLET_DB_PATH", "wallet.db"),
        help="Path to SQLite database file (default: wallet.db or $WALLET_DB_PATH)",
    )
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    server = create_server(db_path=args.db, host=args.host, port=args.port)

    def _shutdown_handler(signum: int, _frame: object) -> None:
        raise KeyboardInterrupt()

    signal.signal(signal.SIGTERM, _shutdown_handler)
    bound_host, bound_port = server.server_address
    print(
        f"Wallet API listening on http://{bound_host}:{bound_port} (db={args.db})",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        server.service.db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
