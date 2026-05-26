"""Coinbase Advanced Trade API v3 client.

Authentication: EC private key JWT (ES256) — same pattern as the existing
coinbase-bot in the workspace.  PyJWT + cryptography must be installed.

Trading pair: BTC-GBP.
Fee model:    0.6% taker fee per leg (standard tier, <$10k/month volume).
              Round-trip cost: ~1.2%.
"""

from __future__ import annotations

import json
import logging
import secrets
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

logger = logging.getLogger("bitcoin_network_mapper.coinbase_client")

# ── Constants ─────────────────────────────────────────────────────────────────
COINBASE_API_HOST = "api.coinbase.com"
COINBASE_API_BASE = "https://api.coinbase.com"
PRODUCT_ID = "BTC-GBP"
TAKER_FEE_PCT = 0.006  # 0.6% per leg; 1.2% round-trip

_JWT_READY = False
try:
    import jwt as _jwt_lib
    from cryptography.hazmat.primitives import serialization as _serialization

    _JWT_READY = True
except ImportError:
    pass


# ── Exceptions ────────────────────────────────────────────────────────────────


class CoinbaseError(Exception):
    """Raised for Coinbase API errors."""


class CoinbaseAuthError(CoinbaseError):
    """Raised when JWT dependencies are missing or auth fails."""


@dataclass(frozen=True)
class OrderExecution:
    """Normalized execution details extracted from an order response."""

    order_id: str
    status: str
    completion_percentage: float
    filled_size: float
    average_filled_price: float | None
    total_fees: float | None
    filled_value: float | None
    total_value_after_fees: float | None
    settled: bool


def _to_float(value: object) -> float | None:
    """Convert a Coinbase numeric field to float when present."""
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_order_execution(payload: dict) -> OrderExecution | None:
    """Return normalized execution details from a get-order payload."""
    order = payload.get("order") if isinstance(payload.get("order"), dict) else payload
    if not isinstance(order, dict):
        return None
    order_id = str(order.get("order_id") or "")
    if not order_id:
        return None
    completion = _to_float(order.get("completion_percentage")) or 0.0
    return OrderExecution(
        order_id=order_id,
        status=str(order.get("status") or ""),
        completion_percentage=completion,
        filled_size=_to_float(order.get("filled_size")) or 0.0,
        average_filled_price=_to_float(order.get("average_filled_price")),
        total_fees=_to_float(order.get("total_fees") or order.get("fee")),
        filled_value=_to_float(order.get("filled_value")),
        total_value_after_fees=_to_float(order.get("total_value_after_fees")),
        settled=bool(order.get("settled", False)),
    )


# ── Public helper (no auth) ───────────────────────────────────────────────────


def get_spot_price_gbp() -> float | None:
    """Return current BTC-GBP spot price from Coinbase public API (no auth needed)."""
    try:
        req = urllib.request.Request(
            "https://api.coinbase.com/v2/prices/BTC-GBP/spot",
            headers={"User-Agent": "bitcoin-network-mapper/1.0"},
        )
        with urllib.request.urlopen(req, timeout=6) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return float(data["data"]["amount"])
    except Exception:  # noqa: BLE001
        logger.debug("BTC-GBP spot price fetch failed", exc_info=True)
        return None


# ── Authenticated client ──────────────────────────────────────────────────────


class CoinbaseClient:
    """Thin wrapper around Coinbase Advanced Trade API v3 with JWT auth."""

    def __init__(self, key_name: str, key_secret: str) -> None:
        if not _JWT_READY:
            raise CoinbaseAuthError(
                "PyJWT and cryptography are required for Coinbase API. "
                "They are listed in requirements.txt — ensure the image is rebuilt."
            )
        self._key_name = key_name
        self._key_secret = key_secret

    # ── Auth ──────────────────────────────────────────────────────────────────

    def _make_jwt(self, method: str, path: str) -> str:
        uri = f"{method} {COINBASE_API_HOST}{path}"
        private_key = _serialization.load_pem_private_key(
            self._key_secret.encode("utf-8"), password=None
        )
        payload = {
            "sub": self._key_name,
            "iss": "cdp",
            "nbf": int(time.time()),
            "exp": int(time.time()) + 120,
            "uri": uri,
        }
        return _jwt_lib.encode(
            payload,
            private_key,
            algorithm="ES256",
            headers={"kid": self._key_name, "nonce": secrets.token_hex()},
        )

    # ── HTTP ──────────────────────────────────────────────────────────────────

    def _request(
        self,
        method: str,
        path: str,
        body: dict | None = None,
        timeout: int = 10,
    ) -> dict:
        token = self._make_jwt(method, path)
        url = f"{COINBASE_API_BASE}{path}"
        data = json.dumps(body).encode("utf-8") if body else None
        req = urllib.request.Request(
            url,
            data=data,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body_text = exc.read().decode("utf-8", errors="replace")
            logger.error("Coinbase %s %s -> %s: %s", method, path, exc.code, body_text)
            raise CoinbaseError(f"HTTP {exc.code}: {body_text}") from exc
        except urllib.error.URLError as exc:
            raise CoinbaseError(str(exc)) from exc

    # ── Account info ──────────────────────────────────────────────────────────

    def get_accounts(self) -> list[dict]:
        """Return all brokerage accounts (handles pagination)."""
        accounts: list[dict] = []
        cursor: str | None = None
        while True:
            path = "/api/v3/brokerage/accounts"
            if cursor:
                path += f"?cursor={cursor}"
            resp = self._request("GET", path)
            accounts.extend(resp.get("accounts") or [])
            cursor = resp.get("cursor") or None
            if not cursor:
                break
        return accounts

    def get_gbp_balance(self) -> float:
        """Return available GBP wallet balance."""
        for acct in self.get_accounts():
            if acct.get("currency") == "GBP":
                return float((acct.get("available_balance") or {}).get("value", 0.0))
        return 0.0

    def get_btc_balance(self) -> float:
        """Return available BTC wallet balance."""
        for acct in self.get_accounts():
            if acct.get("currency") == "BTC":
                return float((acct.get("available_balance") or {}).get("value", 0.0))
        return 0.0

    # ── Orders ────────────────────────────────────────────────────────────────

    def place_market_buy(self, quote_size_gbp: float) -> dict:
        """Place a market BUY order for quote_size_gbp GBP worth of BTC.

        Returns the raw API response.  The order fills immediately (IOC).
        """
        client_order_id = f"bnm-buy-{secrets.token_hex(6)}-{int(time.time())}"
        logger.info(
            "Placing market BUY %s quote=GBP%.2f client_id=%s",
            PRODUCT_ID,
            quote_size_gbp,
            client_order_id,
        )
        return self._request(
            "POST",
            "/api/v3/brokerage/orders",
            body={
                "client_order_id": client_order_id,
                "product_id": PRODUCT_ID,
                "side": "BUY",
                "order_configuration": {
                    "market_market_ioc": {"quote_size": str(round(quote_size_gbp, 2))}
                },
            },
        )

    def place_market_sell(self, base_size_btc: float) -> dict:
        """Place a market SELL order for base_size_btc BTC.

        Returns the raw API response.  The order fills immediately (IOC).
        """
        client_order_id = f"bnm-sell-{secrets.token_hex(6)}-{int(time.time())}"
        logger.info(
            "Placing market SELL %s base=%.8f BTC client_id=%s",
            PRODUCT_ID,
            base_size_btc,
            client_order_id,
        )
        return self._request(
            "POST",
            "/api/v3/brokerage/orders",
            body={
                "client_order_id": client_order_id,
                "product_id": PRODUCT_ID,
                "side": "SELL",
                "order_configuration": {"market_market_ioc": {"base_size": f"{base_size_btc:.8f}"}},
            },
        )

    def get_order(self, order_id: str) -> dict:
        """Fetch a single order by its exchange order ID."""
        return self._request("GET", f"/api/v3/brokerage/orders/historical/{order_id}")

    def wait_for_order_execution(
        self,
        order_id: str,
        *,
        attempts: int = 6,
        delay_seconds: float = 0.5,
    ) -> OrderExecution | None:
        """Poll an order until it reaches a terminal state or attempts are exhausted."""
        terminal_statuses = {"FILLED", "CANCELLED", "EXPIRED", "FAILED"}
        last_seen: OrderExecution | None = None
        for attempt in range(max(attempts, 1)):
            execution = _parse_order_execution(self.get_order(order_id))
            if execution is None:
                return None
            last_seen = execution
            if execution.status in terminal_statuses:
                return execution
            if attempt < max(attempts, 1) - 1:
                time.sleep(max(delay_seconds, 0.0))
        return last_seen
