"""HTTP JSON API server for the wallet service."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import sys
import traceback
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import unquote, urlsplit

from wallet.db import Database
from wallet.models import ValidationError, WalletError
from wallet.service import WalletService

MAX_BODY_BYTES = 65536

_ACCOUNT_ROUTE_RE = re.compile(r"^/accounts/([^/]+)$")
_DEPOSIT_ROUTE_RE = re.compile(r"^/accounts/([^/]+)/deposits$")


class WalletHTTPServer(ThreadingHTTPServer):
    """Threaded HTTP server carrying a shared WalletService instance."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: Tuple[str, int],
        service: WalletService,
        *,
        quiet: bool = False,
    ) -> None:
        self.service = service
        self.quiet = quiet
        super().__init__(server_address, WalletRequestHandler)


class WalletRequestHandler(BaseHTTPRequestHandler):
    """Routes wallet HTTP requests and serializes JSON responses."""

    server: WalletHTTPServer

    def log_message(self, format: str, *args: Any) -> None:
        if getattr(self.server, "quiet", False):
            return
        super().log_message(format, *args)

    def do_GET(self) -> None:
        self._handle_request("GET")

    def do_POST(self) -> None:
        self._handle_request("POST")

    def do_PUT(self) -> None:
        self._handle_request("PUT")

    def do_PATCH(self) -> None:
        self._handle_request("PATCH")

    def do_DELETE(self) -> None:
        self._handle_request("DELETE")

    def _handle_request(self, method: str) -> None:
        try:
            path = self._normalized_path()
            status, body, extra_headers = self._dispatch(method, path)
            self._send_json(status, body, extra_headers=extra_headers)
        except WalletError as exc:
            self._send_json(exc.status_code, exc.to_error_payload())
        except Exception:
            traceback.print_exc(file=sys.stderr)
            self._send_json(
                500,
                {
                    "error": {
                        "code": "internal_error",
                        "message": "Internal server error",
                    }
                },
            )

    def _normalized_path(self) -> str:
        raw_path = urlsplit(self.path).path
        if raw_path != "/" and raw_path.endswith("/"):
            return raw_path[:-1]
        return raw_path

    def _dispatch(
        self, method: str, path: str
    ) -> Tuple[int, Dict[str, Any], Optional[Dict[str, str]]]:
        if path == "/health":
            if method != "GET":
                return self._method_not_allowed(["GET"])
            return 200, {"status": "ok"}, None

        if path == "/accounts":
            if method != "POST":
                return self._method_not_allowed(["POST"])
            body = self._read_json_object(allow_empty=True, allowed_keys={"name"})
            idem_key = self._read_idempotency_key()
            account = self.server.service.create_account(
                name=body.get("name"),
                idempotency_key=idem_key,
            )
            return 201, account.to_dict(), None

        account_match = _ACCOUNT_ROUTE_RE.match(path)
        if account_match:
            if method != "GET":
                return self._method_not_allowed(["GET"])
            account_id = unquote(account_match.group(1))
            account = self.server.service.get_account(account_id)
            return 200, account.to_dict(), None

        deposit_match = _DEPOSIT_ROUTE_RE.match(path)
        if deposit_match:
            if method != "POST":
                return self._method_not_allowed(["POST"])
            account_id = unquote(deposit_match.group(1))
            body = self._read_json_object(
                allow_empty=False,
                required_keys={"amount_paise"},
                allowed_keys={"amount_paise"},
            )
            idem_key = self._read_idempotency_key()
            result = self.server.service.deposit(
                account_id=account_id,
                amount_paise=body["amount_paise"],
                idempotency_key=idem_key,
            )
            return 201, result.to_dict(), None

        if path == "/transfers":
            if method != "POST":
                return self._method_not_allowed(["POST"])
            body = self._read_json_object(
                allow_empty=False,
                required_keys={"from_account_id", "to_account_id", "amount_paise"},
                allowed_keys={"from_account_id", "to_account_id", "amount_paise"},
            )
            idem_key = self._read_idempotency_key()
            result = self.server.service.transfer(
                from_account_id=body["from_account_id"],
                to_account_id=body["to_account_id"],
                amount_paise=body["amount_paise"],
                idempotency_key=idem_key,
            )
            return 201, result.to_dict(), None

        return (
            404,
            {"error": {"code": "not_found", "message": f"Route '{path}' not found"}},
            None,
        )

    def _method_not_allowed(
        self, allowed: List[str]
    ) -> Tuple[int, Dict[str, Any], Dict[str, str]]:
        return (
            405,
            {
                "error": {
                    "code": "method_not_allowed",
                    "message": f"Method {self.command} is not allowed on this route",
                }
            },
            {"Allow": ", ".join(allowed)},
        )

    def _read_idempotency_key(self) -> Optional[str]:
        values = self.headers.get_all("Idempotency-Key")
        if not values:
            return None
        if len(values) > 1:
            raise ValidationError("Multiple Idempotency-Key headers are not allowed")
        return values[0]

    def _read_json_object(
        self,
        *,
        allow_empty: bool,
        required_keys: Optional[Set[str]] = None,
        allowed_keys: Optional[Set[str]] = None,
    ) -> Dict[str, Any]:
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            if allow_empty:
                return {}
            raise ValidationError("Request body is required and must be a JSON object")

        try:
            content_length = int(raw_len)
        except ValueError:
            raise ValidationError("Invalid Content-Length header")

        if content_length < 0:
            raise ValidationError("Invalid Content-Length header")
        if content_length > MAX_BODY_BYTES:
            raise WalletError(
                f"Request body exceeds limit of {MAX_BODY_BYTES} bytes",
                code="payload_too_large",
                status_code=413,
            )

        raw_bytes = self.rfile.read(content_length) if content_length > 0 else b""
        if not raw_bytes.strip():
            if allow_empty:
                return {}
            raise ValidationError("Request body is required and must be a JSON object")

        try:
            parsed = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValidationError(f"Malformed JSON request body: {exc}")

        if not isinstance(parsed, dict):
            raise ValidationError("Request body must be a JSON object")

        if allowed_keys is not None:
            unknown = sorted(set(parsed.keys()) - allowed_keys)
            if unknown:
                raise ValidationError(f"Unexpected field(s): {', '.join(unknown)}")

        if required_keys is not None:
            missing = sorted(required_keys - set(parsed.keys()))
            if missing:
                raise ValidationError(f"Missing required field(s): {', '.join(missing)}")

        return parsed

    def _send_json(
        self,
        status_code: int,
        payload: Dict[str, Any],
        *,
        extra_headers: Optional[Dict[str, str]] = None,
    ) -> None:
        encoded = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        try:
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            if extra_headers:
                for key, value in extra_headers.items():
                    self.send_header(key, value)
            self.end_headers()
            self.wfile.write(encoded)
        except (BrokenPipeError, ConnectionResetError):
            pass


def create_server(
    db_path: str = "wallet.db",
    host: str = "127.0.0.1",
    port: int = 8000,
    *,
    quiet: bool = False,
) -> WalletHTTPServer:
    """Create a configured WalletHTTPServer backed by SQLite at db_path."""
    db = Database(db_path=db_path)
    service = WalletService(db)
    return WalletHTTPServer((host, port), service, quiet=quiet)
