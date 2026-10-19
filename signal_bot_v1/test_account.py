from __future__ import annotations

import base64
import hashlib
import hmac
import json
import unittest
from unittest.mock import patch

from account import CEXIOAccountClient


class CEXIOAccountClientTests(unittest.TestCase):
    def test_signs_balance_request_and_returns_account_balances(self) -> None:
        secret = b"test-secret"
        api_secret = base64.b64encode(secret).decode("ascii")
        response_body = {
            "ok": "ok",
            "data": {
                "balancesPerAccounts": {
                    "": {"USDT": {"balance": "25.0", "balanceOnHold": "0.0"}}
                }
            },
        }
        client = CEXIOAccountClient("test-key", api_secret)
        params = '{"accountIds":[]}'
        timestamp = "1"
        expected_signature = base64.b64encode(
            hmac.new(
                secret,
                f"{client.ACTION}{timestamp}{params}".encode("utf-8"),
                hashlib.sha256,
            ).digest()
        ).decode("ascii")

        with (
            patch("account.time.time", return_value=1),
            patch("account.urlopen") as mocked_urlopen,
        ):
            mocked_urlopen.return_value.__enter__.return_value.read.return_value = json.dumps(
                response_body
            ).encode("utf-8")

            balances = client.get_balances()

        request = mocked_urlopen.call_args.args[0]
        self.assertEqual(request.full_url, f"{client.API_URL}{client.ACTION}")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.data, params.encode("utf-8"))
        self.assertEqual(request.get_header("X-aggr-key"), "test-key")
        self.assertEqual(request.get_header("X-aggr-timestamp"), timestamp)
        self.assertEqual(request.get_header("X-aggr-signature"), expected_signature)
        self.assertEqual(balances, response_body["data"]["balancesPerAccounts"])

    def test_rejects_non_successful_account_response(self) -> None:
        client = CEXIOAccountClient("test-key", base64.b64encode(b"secret").decode("ascii"))
        with patch("account.urlopen") as mocked_urlopen:
            mocked_urlopen.return_value.__enter__.return_value.read.return_value = (
                b'{"error":"Authorization Failed"}'
            )

            with self.assertRaisesRegex(RuntimeError, "Authorization Failed"):
                client.get_balances()

    def test_rejects_non_base64_secret(self) -> None:
        with self.assertRaisesRegex(ValueError, "base64-encoded"):
            CEXIOAccountClient("test-key", "not-a-valid-secret")


if __name__ == "__main__":
    unittest.main()
