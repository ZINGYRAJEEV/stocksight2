"""Tests for Markov Regime → eToro order planning (no network)."""

from __future__ import annotations

import unittest

from markov_etoro import build_order_plans, etoro_symbol, held_symbols, place_plans
from markov_regime import MarkovRegimeResult


def _r(ticker="AAPL", status="Eligible - ok", signal=0.3, price=100.0, stop=92.0, t2=116.0, value=400.0, fd=1, risk=40.0):
    return MarkovRegimeResult(
        ticker=ticker, raw_ticker=ticker, current_state="Bull", cum_return_20d_pct=6.0,
        signal_1d=signal, signal_nd=signal, forecast_days=fd, p_bull_1d=50, p_side_1d=30, p_bear_1d=20,
        persistence_bull=80, persistence_side=60, persistence_bear=70, stationary_bull=40, stationary_bear=20,
        hmm_state="Bull", hmm_agrees=True, walk_forward_acc=0.6, position_hint="", action="",
        last_price=price, stop_price=stop, target_2r=t2, suggested_position_value=value, planned_risk_amount=risk, risk_status=status,
    )


class TestPlans(unittest.TestCase):
    def test_symbol_mapping(self):
        self.assertEqual(etoro_symbol("brk-b"), "BRK.B")
        self.assertEqual(etoro_symbol("AAPL"), "AAPL")

    def test_nse_market_gives_nothing(self):
        self.assertEqual(build_order_plans([_r()], market="NSE", max_amount_usd=50), [])

    def test_eligible_long_capped_with_stop_and_tp(self):
        [p] = build_order_plans([_r()], market="US", max_amount_usd=50)
        self.assertTrue(p.ready)
        self.assertEqual((p.symbol, p.amount_usd, p.stop, p.take_profit), ("AAPL", 50.0, 92.0, 116.0))

    def test_caution_and_avoid_filtered(self):
        rows = [_r("A", "Caution - x"), _r("B", "Avoid long - y", signal=-0.2)]
        self.assertEqual(build_order_plans(rows, market="US", max_amount_usd=50), [])
        [p] = build_order_plans(rows, market="US", max_amount_usd=50, include_caution=True)
        self.assertEqual(p.symbol, "A")

    def test_skip_reasons(self):
        rows = [_r("HELD"), _r("NOSTOP", stop=0.0), _r("BADSTOP", stop=101.0), _r("TINY", risk=0.5)]
        plans = {p.symbol: p for p in build_order_plans(rows, market="US", max_amount_usd=50, held_symbols={"held"})}
        self.assertIn("already holding", plans["HELD"].skip_reason)
        self.assertIn("stop", plans["NOSTOP"].skip_reason)
        self.assertIn("stop", plans["BADSTOP"].skip_reason)
        self.assertIn("minimum", plans["TINY"].skip_reason)

    def test_fractional_sizing_for_expensive_stock(self):
        # $700 stock, $60 stop distance, $36 planned risk -> $420 by risk, though whole shares = 0
        [p] = build_order_plans([_r("META", price=700.0, stop=640.0, t2=820.0, value=0.0, risk=36.0)],
                                market="US", max_amount_usd=1000)
        self.assertTrue(p.ready)
        self.assertAlmostEqual(p.amount_usd, 420.0)

    def test_no_take_profit_option(self):
        [p] = build_order_plans([_r()], market="US", max_amount_usd=50, use_take_profit=False)
        self.assertIsNone(p.take_profit)

    def test_nd_signal_used_for_multi_day_horizon(self):
        r = _r(fd=3)
        r.signal_1d, r.signal_nd = -0.1, 0.25
        [p] = build_order_plans([r], market="US", max_amount_usd=50)
        self.assertEqual(p.signal, 0.25)


class _FakeClient:
    def __init__(self):
        self.calls = []

    def open_position(self, symbol, **kw):
        self.calls.append((symbol, kw))
        return type("R", (), {"ok": True, "message": "ok", "order_id": None})()

    def positions(self):
        return [{"instrumentID": 1001}]

    def instrument_id(self, sym):
        return {"AAPL": 1001, "MSFT": 1004}[sym]


class TestPlace(unittest.TestCase):
    def test_only_ready_plans_sent_with_stop(self):
        plans = build_order_plans([_r("AAPL"), _r("BAD", stop=0)], market="US", max_amount_usd=50)
        c = _FakeClient()
        out = place_plans(c, plans, dry_run=True)
        self.assertEqual(len(out), 1)
        sym, kw = c.calls[0]
        self.assertEqual(sym, "AAPL")
        self.assertEqual(kw["stop_loss"], 92.0)
        self.assertTrue(kw["dry_run"])
        self.assertEqual(kw["source"], "markov_regime")

    def test_held_symbols(self):
        self.assertEqual(held_symbols(_FakeClient(), ["AAPL", "MSFT", "ZZZ"]), {"AAPL"})


if __name__ == "__main__":
    unittest.main()
