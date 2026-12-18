"""Tests for NDX v3 trend-gated volatility ladder."""

from __future__ import annotations

import unittest

import numpy as np
import pandas as pd

from position_trading_v3 import V3Config, held_tiers, review_days, tier_weights, vol_tier


def _series(n=600, drift=0.0008, vol=0.01, seed=1):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2015-01-01", periods=n)
    return pd.Series(100 * np.cumprod(1 + drift + vol * rng.standard_normal(n)), index=idx)


class TestV3(unittest.TestCase):
    def test_vol_tier_boundaries(self):
        s = pd.Series([0.05, 0.10, 0.12, 0.25 / 1.5, 0.30, 0.50, 0.60, np.nan])
        self.assertEqual(vol_tier(s, 0.25).tolist(), [3, 3, 2, 2, 1, 1, 0, 0])

    def test_review_days_are_week_ends(self):
        idx = pd.bdate_range("2026-01-05", periods=10)  # Mon..Fri x2
        rv = review_days(idx)
        self.assertEqual([d.weekday() for d, r in zip(idx, rv) if r], [4, 4])

    def test_cash_below_trend_and_during_warmup(self):
        c = _series(drift=-0.002)
        rec = held_tiers(c, V3Config())
        self.assertTrue((rec["held"].iloc[:250] == 0).all())
        self.assertTrue((rec.loc[rec["Close"] <= rec["SMA"], "desired"] == 0).all())

    def test_ratchet_adds_risk_only_on_review_days_and_cuts_any_day(self):
        rec = held_tiers(_series(), V3Config())
        prev = rec["held"].shift(1).fillna(0)
        up = rec["held"] > prev
        down = rec["held"] < prev
        self.assertTrue(rec.loc[up, "review"].all())
        self.assertTrue((rec.loc[down, "held"] == rec.loc[down, "desired"]).all())

    def test_no_lookahead(self):
        c = _series(n=700, seed=3)
        for cand in ("A", "B", "C"):
            full = held_tiers(c, V3Config(candidate=cand))["held"]
            for p in (300, 450, 699):
                self.assertEqual(held_tiers(c.iloc[: p + 1], V3Config(candidate=cand))["held"].iloc[-1], full.iloc[p])

    def test_weights_one_instrument_at_a_time(self):
        w = tier_weights(pd.Series([0, 1, 2, 3]))
        self.assertEqual(w.sum(axis=1).tolist(), [0.0, 1.0, 1.0, 1.0])
        self.assertEqual(w.iloc[3]["TQQQ"], 1.0)

    def test_candidate_c_is_qld_or_cash(self):
        rec = held_tiers(_series(), V3Config(candidate="C"))
        self.assertTrue(set(rec["held"].unique()) <= {0, 2})

    def test_parameter_hash_changes(self):
        self.assertNotEqual(V3Config().parameter_hash(), V3Config(trend_window=200).parameter_hash())


if __name__ == "__main__":
    unittest.main()
