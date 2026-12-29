from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import math
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from typing import Any


class KrakenAccountClient:
    API_URL = "https://api.kraken.com/0/private"
    PATH = "/0/private/Balance"
    def __init__(self, api_key: str, api_secret: str, timeout: float = 20.0) -> None:
        if not api_key.strip():
            raise ValueError("Kraken API key cannot be empty")
        if timeout <= 0:
            raise ValueError("Kraken request timeout must be positive")
        try:
            secret = base64.b64decode(api_secret.strip(), validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("KRAKEN_API_SECRET must be a base64-encoded private API key") from exc
        if not secret:
            raise ValueError("Kraken API secret cannot be empty")

        self._api_key = api_key.strip()
        self._secret = secret
        self._timeout = timeout
        self._last_nonce = 0

    def _next_nonce(self) -> str:
        nonce = max(int(time.time() * 1000), self._last_nonce + 1)
        self._last_nonce = nonce
        return str(nonce)

    def _get_signature(self, path: str, nonce: str, post_data: str) -> str:
        encoded = (nonce + post_data).encode("utf-8")
        message = path.encode("ascii") + hashlib.sha256(encoded).digest()
        signature = hmac.new(self._secret, message, hashlib.sha512).digest()
        return base64.b64encode(signature).decode("ascii")

    def _private_request(self, endpoint: str, parameters: dict[str, str]) -> dict[str, Any]:
        path = f"/0/private/{endpoint}"
        nonce = self._next_nonce()
        post_data = urlencode({"nonce": nonce, **parameters})
        signature = self._get_signature(path, nonce, post_data)
        request = Request(
            f"{self.API_URL}/{endpoint}",
            data=post_data.encode("ascii"),
            headers={
                "API-Key": self._api_key,
                "API-Sign": signature,
                "Content-Type": "application/x-www-form-urlencoded",
                "User-Agent": "Kraken-Signal-Bot/1.0",
            },
            method="POST",
        )

        try:
            with urlopen(request, timeout=self._timeout) as response:
                response_body = response.read().decode("utf-8")
        except HTTPError as exc:
            raise RuntimeError(f"Kraken account request failed with HTTP {exc.code}") from exc
        except URLError as exc:
            raise RuntimeError(f"Could not connect to Kraken: {exc.reason}") from exc

        try:
            result = json.loads(response_body)
        except json.JSONDecodeError as exc:
            raise RuntimeError("Kraken returned an invalid JSON response") from exc

        if not isinstance(result, dict):
            raise RuntimeError("Kraken returned an invalid account response")
        errors = result.get("error", [])
        if errors:
            raise RuntimeError(f"Kraken account request failed: {', '.join(errors)}")
        payload = result.get("result")
        if not isinstance(payload, dict):
            raise RuntimeError(f"Kraken {endpoint} response did not contain result data")
        return payload

    def get_balances(self) -> dict[str, str]:
        balances = self._private_request("Balance", {"assetVersion": "1"})
        if not all(isinstance(asset, str) and isinstance(amount, str)
                   for asset, amount in balances.items()):
            raise RuntimeError("Kraken returned invalid balance data")
        return balances

    def get_extended_balances(self) -> dict[str, dict[str, str]]:
        balances = self._private_request("BalanceEx", {})
        if not all(
            isinstance(asset, str)
            and isinstance(values, dict)
            and all(isinstance(key, str) and isinstance(value, str) for key, value in values.items())
            for asset, values in balances.items()
        ):
            raise RuntimeError("Kraken returned invalid extended balance data")
        return balances

    def add_market_order(
        self,
        pair: str,
        side: str,
        volume: float,
        userref: int,
        volume_in_quote: bool = False,
    ) -> str:
        if side not in {"buy", "sell"}:
            raise ValueError("Market order side must be buy or sell")
        if not math.isfinite(volume) or volume <= 0:
            raise ValueError("Market order volume must be positive and finite")
        parameters = {
            "pair": pair,
            "type": side,
            "ordertype": "market",
            "volume": f"{volume:.8f}",
            "userref": str(userref),
        }
        if volume_in_quote:
            if side != "buy":
                raise ValueError("Quote-currency volume is supported only for market buys.")
            parameters["oflags"] = "viqc"
        payload = self._private_request("AddOrder", parameters)
        txids = payload.get("txid")
        if not isinstance(txids, list) or not txids or not all(
            isinstance(txid, str) and txid for txid in txids
        ):
            raise RuntimeError("Kraken did not return an order transaction ID")
        return txids[0]

    def get_orders(
        self, txid: str | None = None, userref: int | None = None
    ) -> dict[str, dict[str, Any]]:
        parameters: dict[str, str] = {"trades": "false"}
        if txid:
            parameters["txid"] = txid
        elif userref is not None:
            parameters["userref"] = str(userref)
        else:
            raise ValueError("An order transaction ID or user reference is required")
        orders = self._private_request("QueryOrders", parameters)
        if not all(isinstance(key, str) and isinstance(order, dict)
                   for key, order in orders.items()):
            raise RuntimeError("Kraken returned invalid order data")
        return orders
