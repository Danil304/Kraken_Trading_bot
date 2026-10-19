from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from typing import Any


class CEXIOAccountClient:
    API_URL = "https://trade.cex.io/api/spot/rest/"
    ACTION = "get_my_account_status_v3"

    def __init__(self, api_key: str, api_secret: str, timeout: float = 20.0) -> None:
        if not api_key.strip():
            raise ValueError("CEX.IO API key cannot be empty")
        if timeout <= 0:
            raise ValueError("CEX.IO request timeout must be positive")
        try:
            secret = base64.b64decode(api_secret.strip(), validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("CEX_API_SECRET must be the base64-encoded secret from CEX.IO") from exc
        if not secret:
            raise ValueError("CEX.IO API secret cannot be empty")

        self._api_key = api_key.strip()
        self._secret = secret
        self._timeout = timeout

    def get_balances(self) -> dict[str, Any]:
        params = {"accountIds": []}
        body = json.dumps(params, separators=(",", ":"))
        timestamp = str(int(time.time()))
        payload = f"{self.ACTION}{timestamp}{body}".encode("utf-8")
        signature = base64.b64encode(
            hmac.new(self._secret, payload, hashlib.sha256).digest()
        ).decode("ascii")
        request = Request(
            f"{self.API_URL}{self.ACTION}",
            data=body.encode("utf-8"),
            headers={
                "X-AGGR-KEY": self._api_key,
                "X-AGGR-TIMESTAMP": timestamp,
                "X-AGGR-SIGNATURE": signature,
                "Content-Type": "application/json",
                "User-Agent": "CEX.IO Spot Trading Python Client",
            },
            method="POST",
        )

        try:
            with urlopen(request, timeout=self._timeout) as response:
                response_body = response.read().decode("utf-8")
        except HTTPError as exc:
            raise RuntimeError(f"CEX.IO account request failed with HTTP {exc.code}") from exc
        except URLError as exc:
            raise RuntimeError(f"Could not connect to CEX.IO: {exc.reason}") from exc

        try:
            result = json.loads(response_body)
        except json.JSONDecodeError as exc:
            raise RuntimeError("CEX.IO returned an invalid JSON response") from exc

        if not isinstance(result, dict) or result.get("ok") != "ok":
            if isinstance(result, dict):
                error = result.get("error", "account request was not successful")
            else:
                error = "invalid response"
            raise RuntimeError(f"CEX.IO account request failed: {error}")

        data = result.get("data")
        balances = data.get("balancesPerAccounts") if isinstance(data, dict) else None
        if not isinstance(balances, dict):
            raise RuntimeError("CEX.IO response did not contain account balances")
        return balances
