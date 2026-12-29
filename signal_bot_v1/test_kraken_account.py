from __future__ import annotations

import base64
import hashlib
import hmac
import json
import unittest
from urllib.parse import parse_qs, urlencode
from unittest.mock import patch

from kraken_account import KrakenAccountClient


class KrakenAccountClientTests(unittest.TestCase):
    def test_signs_balance_request_and_returns_display_asset_balances(self) -> None:
        secret = b"test-private-key"
        api_secret = base64.b64encode(secret).decode("ascii")
        response_body = {
            "error": [],
            "result": {"USD": "25.0", "BTC": "0.001"},
        }
        client = KrakenAccountClient("test-key", api_secret)

        with (
            patch("kraken_account.time.time", return_value=1),
            patch("kraken_account.urlopen") as mocked_urlopen,
        ):
            mocked_urlopen.return_value.__enter__.return_value.read.return_value = json.dumps(
                response_body
            ).encode("utf-8")
            balances = client.get_balances()

        nonce = "1000"
        post_data = urlencode({"nonce": nonce, "assetVersion": 1})
        encoded = (nonce + post_data).encode("utf-8")
        expected_signature = base64.b64encode(
            hmac.new(secret, client.PATH.encode("ascii") + hashlib.sha256(encoded).digest(), hashlib.sha512).digest()
        ).decode("ascii")

        request = mocked_urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.kraken.com/0/private/Balance")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Api-key"), "test-key")
        self.assertEqual(request.get_header("Api-sign"), expected_signature)
        self.assertEqual(balances, response_body["result"])

    def test_rejects_non_successful_account_response(self) -> None:
        client = KrakenAccountClient(
            "test-key", base64.b64encode(b"secret").decode("ascii")
        )
        with patch("kraken_account.urlopen") as mocked_urlopen:
            mocked_urlopen.return_value.__enter__.return_value.read.return_value = (
                b'{"error":["EGeneral:Permission denied"]}'
            )
            with self.assertRaisesRegex(RuntimeError, "Permission denied"):
                client.get_balances()

    def test_rejects_non_base64_secret(self) -> None:
        with self.assertRaisesRegex(ValueError, "base64-encoded"):
            KrakenAccountClient("test-key", "not-a-valid-secret")

    def test_market_buy_uses_quote_notional_and_returns_order_id(self) -> None:
        client = KrakenAccountClient(
            "test-key", base64.b64encode(b"secret").decode("ascii")
        )
        with patch("kraken_account.urlopen") as mocked_urlopen:
            mocked_urlopen.return_value.__enter__.return_value.read.return_value = (
                b'{"error":[],"result":{"txid":["order-1"]}}'
            )

            txid = client.add_market_order(
                "XBTUSDT", "buy", 25.0, 123, volume_in_quote=True
            )

        request = mocked_urlopen.call_args.args[0]
        self.assertEqual(txid, "order-1")
        self.assertTrue(request.full_url.endswith("/AddOrder"))
        parameters = parse_qs(request.data.decode("ascii"))
        self.assertEqual(parameters["pair"], ["XBTUSDT"])
        self.assertEqual(parameters["volume"], ["25.00000000"])
        self.assertEqual(parameters["oflags"], ["viqc"])
        self.assertEqual(parameters["userref"], ["123"])

    def test_reads_extended_available_balances(self) -> None:
        client = KrakenAccountClient(
            "test-key", base64.b64encode(b"secret").decode("ascii")
        )
        with patch("kraken_account.urlopen") as mocked_urlopen:
            mocked_urlopen.return_value.__enter__.return_value.read.return_value = (
                b'{"error":[],"result":{"USDT":{"balance":"50","credit":"0",'
                b'"credit_used":"0","hold_trade":"5"}}}'
            )

            balances = client.get_extended_balances()

        self.assertEqual(balances["USDT"]["balance"], "50")
        self.assertEqual(balances["USDT"]["hold_trade"], "5")


if __name__ == "__main__":
    unittest.main()
