"""Tests for the eToro client: request shapes, safety checks and risk-gate wiring (no network)."""

from __future__ import annotations

import json
import os
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch

import risk_gate
from etoro_client import EtoroClient, EtoroSettings


class _Resp:
    def __init__(self, status: int, data: dict, headers: dict | None = None):
        self.status_code = status
        self._data = data
        self.content = json.dumps(data).encode()
        self.text = json.dumps(data)
        self.headers = headers or {}

    def json(self):
        return self._data


class FakeSession:
    """Answers eToro endpoints from canned data and records every request."""

    def __init__(self, price: float = 100.0, order_status: int = 200, credit: float | None = 10_000.0):
        self.calls: list[dict] = []
        self.price = price
        self.order_status = order_status
        self.credit = credit

    def request(self, method, url, headers=None, params=None, json=None, timeout=None):
        self.calls.append({"method": method, "url": url, "headers": headers, "params": params, "json": json})
        if "/history/candles/" in url:
            return _Resp(200, {"interval": "OneDay", "candles": [{"instrumentId": 1001, "candles": [
                {"instrumentID": 1001, "fromDate": "2026-12-18T00:00:00Z", "open": 2, "high": 3, "low": 1, "close": 2.5, "volume": 9},
                {"instrumentID": 1001, "fromDate": "2026-12-13T00:00:00Z", "open": 1, "high": 1, "low": 1, "close": 9.9, "volume": 0},
                {"instrumentID": 1001, "fromDate": "2026-12-17T00:00:00Z", "open": 1, "high": 2, "low": 1, "close": 1.5, "volume": 8}]}]})
        if "/market-data/instruments/rates" in url:
            return _Resp(200, {"rates": [{"instrumentID": 1001, "bid": self.price - 0.1, "ask": self.price,
                                          "lastExecution": self.price}]})
        if "/market-data/instruments" in url:
            return _Resp(200, {"results": [{"instrumentId": 1001, "symbol": params["symbols"]}]})
        if "/execution/" in url and "/orders" in url and "close" not in url:
            if self.order_status != 200:
                return _Resp(self.order_status, {"title": "Invalid request", "detail": "bad leverage"})
            return _Resp(200, {"token": "t", "orderId": 555, "referenceId": headers["x-request-id"]})
        if "market-close-orders" in url:
            return _Resp(200, {"orderForClose": {"orderID": 777, "positionID": 42}, "token": "t"})
        if "/portfolio" in url:
            port = {"positions": [{"positionID": 42, "instrumentID": 1001, "amount": 50.0}]}
            if self.credit is not None:
                port["credit"] = self.credit
            return _Resp(200, {"clientPortfolio": port})
        return _Resp(404, {"title": "not found"})

    def posts(self):
        return [c for c in self.calls if c["method"] == "POST"]


def _client(env: str = "demo", cap: float = 500.0, max_leverage: int = 3, account_pct: float = 1.0,
            **kw) -> tuple[EtoroClient, FakeSession]:
    session = FakeSession(**kw)
    settings = EtoroSettings(api_key="k", user_key="u", env=env, max_order_usd=cap, usd_inr=85.0,
                             max_leverage=max_leverage, max_account_pct=account_pct)
    return EtoroClient(settings, session=session), session


class _Case(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self._env = patch.dict(os.environ, {"STOCKSIGHT_RISK_DIR": self._tmp.name}, clear=False)
        self._env.start()
        os.environ.pop("STOCKSIGHT_KILL_SWITCH", None)

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()


class TestOpen(_Case):
    def test_demo_buy_by_amount_sends_v2_demo_payload(self):
        client, s = _client()
        res = client.open_position("aapl", amount_usd=200, stop_loss=90, take_profit=120)
        self.assertTrue(res.ok, res.message)
        self.assertEqual(res.order_id, 555)
        [post] = s.posts()
        self.assertTrue(post["url"].endswith("/api/v2/trading/execution/demo/orders"))
        self.assertEqual(post["json"], {"action": "open", "transaction": "buy", "instrumentId": 1001,
                                        "orderType": "mkt", "leverage": 1, "orderCurrency": "usd",
                                        "amount": 200.0, "stopLossRate": 90.0, "takeProfitRate": 120.0})
        h = post["headers"]
        self.assertEqual((h["x-api-key"], h["x-user-key"]), ("k", "u"))
        self.assertTrue(h["x-request-id"])

    def test_real_env_uses_real_path(self):
        client, s = _client(env="real")
        self.assertTrue(client.open_position("AAPL", units=1).ok)
        self.assertTrue(s.posts()[0]["url"].endswith("/api/v2/trading/execution/orders"))

    def test_short_uses_sellshort_and_needs_stop_above(self):
        client, s = _client()
        self.assertFalse(client.open_position("TSLA", amount_usd=100, short=True).ok)  # no SL
        self.assertFalse(client.open_position("TSLA", amount_usd=100, short=True, stop_loss=90).ok)  # SL below
        res = client.open_position("TSLA", amount_usd=100, short=True, stop_loss=110)
        self.assertTrue(res.ok, res.message)
        self.assertEqual(s.posts()[0]["json"]["transaction"], "sellShort")

    def test_leverage_requires_stop_loss(self):
        client, s = _client()
        res = client.open_position("AAPL", amount_usd=100, leverage=2)
        self.assertFalse(res.ok)
        self.assertEqual(s.posts(), [])

    def test_buy_stop_above_price_rejected(self):
        client, s = _client()
        self.assertFalse(client.open_position("AAPL", amount_usd=100, stop_loss=105).ok)
        self.assertEqual(s.posts(), [])

    def test_exposure_cap_counts_leverage(self):
        client, s = _client(cap=500)
        res = client.open_position("AAPL", amount_usd=300, leverage=2, stop_loss=90)
        self.assertFalse(res.ok)
        self.assertIn("cap", res.message)
        self.assertEqual(s.posts(), [])

    def test_leverage_above_cap_blocked_by_default(self):
        client, s = _client(max_leverage=1)
        res = client.open_position("AAPL", amount_usd=50, leverage=2, stop_loss=90)
        self.assertFalse(res.ok)
        self.assertIn("ETORO_MAX_LEVERAGE", res.message)
        self.assertEqual(s.posts(), [])

    def test_default_settings_are_conservative(self):
        d = EtoroSettings()
        self.assertEqual((d.max_order_usd, d.max_leverage, d.max_account_pct, d.env), (100.0, 1, 0.25, "demo"))

    def test_account_share_cap(self):
        client, s = _client(account_pct=0.25, credit=350.0)  # equity 350 + 50 invested = 400 -> cap $100
        res = client.open_position("AAPL", amount_usd=150)
        self.assertFalse(res.ok)
        self.assertIn("ETORO_MAX_ACCOUNT_PCT", res.message)
        self.assertTrue(client.open_position("AAPL", amount_usd=90).ok)

    def test_unknown_account_size_blocks(self):
        client, s = _client(credit=None)
        res = client.open_position("AAPL", amount_usd=10)
        self.assertFalse(res.ok)
        self.assertIn("account size unknown", res.message)
        self.assertEqual(s.posts(), [])

    def test_exactly_one_size(self):
        client, _ = _client()
        self.assertFalse(client.open_position("AAPL").ok)
        self.assertFalse(client.open_position("AAPL", amount_usd=10, units=1).ok)

    def test_kill_switch_blocks_open(self):
        client, s = _client()
        risk_gate.trip_kill_switch("test")
        res = client.open_position("AAPL", amount_usd=100)
        self.assertFalse(res.ok)
        self.assertIn("risk gate", res.message)
        self.assertEqual(s.posts(), [])

    def test_accepted_order_counts_toward_daily_usage_in_inr(self):
        client, _ = _client()
        client.open_position("AAPL", amount_usd=100)
        count, value = risk_gate.today_buy_usage()
        self.assertEqual(count, 1)
        self.assertAlmostEqual(value, 100 * 85.0)

    def test_dry_run_sends_nothing_and_uses_no_quota(self):
        client, s = _client()
        res = client.open_position("AAPL", amount_usd=100, dry_run=True)
        self.assertTrue(res.ok)
        self.assertEqual(s.posts(), [])
        self.assertEqual(risk_gate.today_buy_usage(), (0, 0.0))

    def test_http_error_reported_and_not_counted(self):
        client, _ = _client(order_status=400)
        res = client.open_position("AAPL", amount_usd=100)
        self.assertFalse(res.ok)
        self.assertIn("bad leverage", res.message)
        self.assertEqual(risk_gate.today_buy_usage()[0], 0)

    def test_missing_keys(self):
        client = EtoroClient(EtoroSettings(), session=FakeSession())
        self.assertFalse(client.open_position("AAPL", amount_usd=10).ok)


class TestWaitForOrder(_Case):
    def test_404_right_after_accept_is_retried(self):
        client, s = _client()
        answers = iter([_Resp(404, {"title": "not found"}),
                        _Resp(200, {"status": {"id": 3, "name": "Filled"}, "orderId": 555})])
        s.request = lambda *a, **k: next(answers)
        info = client.wait_for_order(555, timeout=5, poll=0)
        self.assertEqual(info["status"]["id"], 3)


class TestCandles(_Case):
    def test_candles_parsed_oldest_first(self):
        client, s = _client()
        df = client.candles("AAPL", "OneDay", 5000)
        self.assertEqual(list(df.columns), ["Open", "High", "Low", "Close", "Volume"])
        self.assertEqual(df["Close"].tolist(), [1.5, 2.5])  # Sunday 2026-12-13 bar dropped
        self.assertEqual(client.candles("AAPL", "OneDay", drop_weekends=False)["Close"].tolist(), [9.9, 1.5, 2.5])
        self.assertTrue(s.calls[-1]["url"].endswith("/instruments/1001/history/candles/desc/OneDay/1000"))

    def test_bad_interval(self):
        client, _ = _client()
        from etoro_client import EtoroError
        with self.assertRaises(EtoroError):
            client.candles(1001, "Daily")


class TestClose(_Case):
    def test_close_allowed_with_kill_switch_and_demo_key_casing(self):
        client, s = _client()
        risk_gate.trip_kill_switch("test")
        res = client.close_position(42)
        self.assertTrue(res.ok, res.message)
        post = s.posts()[0]
        self.assertTrue(post["url"].endswith("/api/v1/trading/execution/demo/market-close-orders/positions/42"))
        self.assertEqual(post["json"], {"InstrumentID": 1001, "UnitsToDeduct": None})

    def test_real_close_key_casing_and_partial(self):
        client, s = _client(env="real")
        self.assertTrue(client.close_position(42, units=0.5).ok)
        post = s.posts()[0]
        self.assertTrue(post["url"].endswith("/api/v1/trading/execution/market-close-orders/positions/42"))
        self.assertEqual(post["json"], {"InstrumentId": 1001, "UnitsToDeduct": 0.5})

    def test_unknown_position(self):
        client, s = _client()
        self.assertFalse(client.close_position(99).ok)
        self.assertEqual(s.posts(), [])


if __name__ == "__main__":
    unittest.main()
