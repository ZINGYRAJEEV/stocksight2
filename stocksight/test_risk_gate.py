"""Tests for the central pre-trade risk gate and its wiring into Breeze order placement."""

from __future__ import annotations

import os
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

import breeze_data
import risk_gate
from risk_gate import RiskLimits, check_order, record_order

LIMITS = RiskLimits(max_order_value=100_000, max_order_qty=1_000, max_buy_orders_per_day=2, max_daily_buy_value=150_000)


class _RiskDirCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self._env = patch.dict(os.environ, {"STOCKSIGHT_RISK_DIR": self._tmp.name}, clear=False)
        self._env.start()
        os.environ.pop("STOCKSIGHT_KILL_SWITCH", None)
        os.environ.pop("STOCKSIGHT_TRADING_CAPITAL", None)

    def tearDown(self) -> None:
        self._env.stop()
        self._tmp.cleanup()


class TestCheckOrder(_RiskDirCase):
    def test_buy_within_limits_allowed(self):
        d = check_order("RELIANCE.NS", "buy", 10, 2_500.0, limits=LIMITS)
        self.assertTrue(d.allowed, d.reason)
        self.assertEqual(d.order_value, 25_000.0)

    def test_buy_without_price_blocked(self):
        self.assertFalse(check_order("RELIANCE.NS", "buy", 10, None, limits=LIMITS).allowed)

    def test_buy_over_order_value_blocked(self):
        d = check_order("RELIANCE.NS", "buy", 50, 2_500.0, limits=LIMITS)
        self.assertFalse(d.allowed)
        self.assertIn("order value", d.reason)

    def test_quantity_bounds_apply_to_sells_too(self):
        self.assertFalse(check_order("X.NS", "sell", 5_000, 10.0, limits=LIMITS).allowed)
        self.assertFalse(check_order("X.NS", "buy", 0, 10.0, limits=LIMITS).allowed)

    def test_daily_order_count_limit(self):
        for _ in range(2):
            d = check_order("X.NS", "buy", 1, 100.0, limits=LIMITS)
            record_order("X.NS", "buy", 1, d, ok=True, message="ok")
        d = check_order("X.NS", "buy", 1, 100.0, limits=LIMITS)
        self.assertFalse(d.allowed)
        self.assertIn("daily BUY order limit", d.reason)

    def test_rejected_orders_do_not_count(self):
        for _ in range(3):
            d = check_order("X.NS", "buy", 1, 100.0, limits=LIMITS)
            record_order("X.NS", "buy", 1, d, ok=False, message="broker rejected")
        self.assertTrue(check_order("X.NS", "buy", 1, 100.0, limits=LIMITS).allowed)

    def test_daily_value_limit(self):
        d = check_order("X.NS", "buy", 900, 100.0, limits=LIMITS)
        record_order("X.NS", "buy", 900, d, ok=True, message="ok")
        d = check_order("X.NS", "buy", 700, 100.0, limits=LIMITS)
        self.assertFalse(d.allowed)
        self.assertIn("daily BUY value", d.reason)

    def test_kill_switch_blocks_buys_not_sells_and_latches(self):
        risk_gate.trip_kill_switch("test")
        self.assertFalse(check_order("X.NS", "buy", 1, 100.0, limits=LIMITS).allowed)
        self.assertTrue(check_order("X.NS", "sell", 1, 100.0, limits=LIMITS).allowed)
        self.assertTrue(risk_gate.kill_switch_status()[0])
        risk_gate.reset_kill_switch()
        self.assertTrue(check_order("X.NS", "buy", 1, 100.0, limits=LIMITS).allowed)

    def test_kill_switch_env(self):
        with patch.dict(os.environ, {"STOCKSIGHT_KILL_SWITCH": "1"}):
            self.assertFalse(check_order("X.NS", "buy", 1, 100.0, limits=LIMITS).allowed)

    def test_limits_from_env(self):
        with patch.dict(os.environ, {"STOCKSIGHT_MAX_ORDER_VALUE": "5000"}):
            self.assertEqual(RiskLimits.from_settings().max_order_value, 5000.0)

    def test_trading_capital_unknown_is_none(self):
        self.assertIsNone(risk_gate.trading_capital())
        with patch.dict(os.environ, {"STOCKSIGHT_TRADING_CAPITAL": "250000"}):
            self.assertEqual(risk_gate.trading_capital(), 250_000.0)

    def test_every_check_is_audited(self):
        check_order("X.NS", "buy", 1, 100.0, limits=LIMITS)
        events = risk_gate._today_events()
        self.assertEqual(events[-1]["event"], "check")
        self.assertTrue(events[-1]["allowed"])


class TestBreezeWiring(_RiskDirCase):
    def _client(self, stop_ok: bool = True, sell_ok: bool = True) -> MagicMock:
        client = MagicMock()

        def place_order(**kw):
            if kw["order_type"] == "stoploss" and not stop_ok:
                return {"Error": "stop rejected"}
            if kw["action"] == "sell" and kw["order_type"] == "market" and not sell_ok:
                return {"Error": "sell rejected"}
            return {"Success": {"order_id": "1"}}

        client.place_order.side_effect = place_order
        return client

    def _patch(self, client):
        return (
            patch.object(breeze_data, "_get_client", return_value=client),
            patch.object(breeze_data, "_resolve_stock_code", side_effect=lambda c, e, s: s),
            patch.object(breeze_data, "get_ltp", return_value=None),
        )

    def test_blocked_buy_never_reaches_broker(self):
        client = self._client()
        p1, p2, p3 = self._patch(client)
        with p1, p2, p3, patch.dict(os.environ, {"STOCKSIGHT_KILL_SWITCH": "1"}):
            ok, msg, _ = breeze_data.place_buy_order("RELIANCE.NS", 1, ref_price=2_500.0)
        self.assertFalse(ok)
        self.assertIn("risk gate", msg)
        client.place_order.assert_not_called()

    def test_market_buy_without_any_price_blocked(self):
        client = self._client()
        p1, p2, p3 = self._patch(client)
        with p1, p2, p3:
            ok, msg, _ = breeze_data.place_buy_order("RELIANCE.NS", 1)
        self.assertFalse(ok)
        client.place_order.assert_not_called()

    def test_buy_with_stop_success(self):
        client = self._client()
        p1, p2, p3 = self._patch(client)
        with p1, p2, p3:
            ok, msg = breeze_data.place_buy_with_stop("RELIANCE.NS", 2, 2_400.0, ref_price=2_500.0)
        self.assertTrue(ok, msg)
        self.assertEqual(client.place_order.call_count, 2)

    def test_stop_failure_flattens_position(self):
        client = self._client(stop_ok=False)
        p1, p2, p3 = self._patch(client)
        with p1, p2, p3:
            ok, msg = breeze_data.place_buy_with_stop("RELIANCE.NS", 2, 2_400.0, ref_price=2_500.0)
        self.assertFalse(ok)
        self.assertIn("flattened", msg)
        actions = [(c.kwargs["action"], c.kwargs["order_type"]) for c in client.place_order.call_args_list]
        self.assertEqual(actions, [("buy", "market"), ("sell", "stoploss"), ("sell", "stoploss"), ("sell", "market")])
        self.assertFalse(risk_gate.kill_switch_status()[0])

    def test_stop_and_exit_failure_trips_kill_switch(self):
        client = self._client(stop_ok=False, sell_ok=False)
        p1, p2, p3 = self._patch(client)
        with p1, p2, p3:
            ok, msg = breeze_data.place_buy_with_stop("RELIANCE.NS", 2, 2_400.0, ref_price=2_500.0)
        self.assertTrue(ok)  # position is (probably) still open
        self.assertIn("UNPROTECTED", msg)
        self.assertTrue(risk_gate.kill_switch_status()[0])
        with p1, p2, p3:
            ok2, msg2, _ = breeze_data.place_buy_order("TCS.NS", 1, ref_price=3_000.0)
        self.assertFalse(ok2)
        self.assertIn("kill switch", msg2)


if __name__ == "__main__":
    unittest.main()
