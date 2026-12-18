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

    def __init__(self, price: float = 100.0, order_status: int = 200):
        self.calls: list[dict] = []
        self.price = price
        self.order_status = order_status

    def request(self, method, url, headers=None, params=None, json=None, timeout=None):
        self.calls.append({"method": method, "url": url, "headers": headers, "params": params, "json": json})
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
            return _Resp(200, {"clientPortfolio": {"positions": [{"positionID": 42, "instrumentID": 1001}]}})
        return _Resp(404, {"title": "not found"})

    def posts(self):
        return [c for c in self.calls if c["method"] == "POST"]


def _client(env: str = "demo", cap: float = 500.0, **kw) -> tuple[EtoroClient, FakeSession]:
    session = FakeSession(**kw)
    settings = EtoroSettings(api_key="k", user_key="u", env=env, max_order_usd=cap, usd_inr=85.0)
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
