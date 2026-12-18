"""Deterministic tests for the NDX / TQQQ / SQQQ position-trading engine (v2.0 rules)."""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
import pandas as pd

from position_trading_analytics import (
    build_analytics,
    drawdown_episodes,
    period_split,
    rolling_window_stats,
    strategy_decay,
)
from position_trading_execution import ExecutionConfig, validate_execution_config
from position_trading_paper import (
    PaperAccountError,
    account_summary,
    load_account,
    new_account,
    prices_on_date,
    save_account,
    step_account,
)
from position_trading_provider import (
    PolygonPositionProvider,
    YahooPositionProvider,
    _maybe_drop_today,
    load_ohlcv_csv,
    normalize_us_history,
    session_state,
)
from position_trading_screener import run_position_command
from position_trading_strategy import (
    PositionTradingConfig,
    align_close_to_index,
    allocate_from_indicators,
    calculate_share_deltas,
    compare_proxy_to_real,
    compute_indicators,
    evaluate_position,
    run_position_backtest,
    update_drawdown_level,
)

CFG = PositionTradingConfig()


def _ohlcv(values, spread: float = 0.01) -> pd.DataFrame:
    close = np.asarray(values, dtype=float)
    idx = pd.date_range("2020-01-01", periods=len(close), freq="B")
    return pd.DataFrame(
        {"Open": close, "High": close * (1 + spread), "Low": close * (1 - spread),
         "Close": close, "Volume": 1_000_000.0},
        index=idx,
    )


def _alloc(close=110.0, sma200=100.0, sma50=105.0, roc=3.0, atr=0.015, **overlays):
    return allocate_from_indicators(pd.Timestamp("2024-01-02"), close, sma200, sma50, roc, atr, CFG, **overlays)


class TestAllocationStates(unittest.TestCase):
    def test_strong_bull_is_full_tqqq(self):
        a = _alloc()
        self.assertEqual((a.state, a.tqqq_target, a.sqqq_target, a.cash_target), ("STRONG_BULL", 1.0, 0.0, 0.0))

    def test_moderate_bull_when_trend_or_volatility_not_strong(self):
        weak_trend = _alloc(sma50=95.0)
        high_atr = _alloc(atr=0.03)
        for a in (weak_trend, high_atr):
            self.assertEqual(a.state, "MODERATE_BULL")
            self.assertEqual((a.tqqq_target, a.cash_target), (0.75, 0.25))

    def test_weak_bull_negative_roc(self):
        a = _alloc(roc=-2.0)
        self.assertEqual((a.state, a.tqqq_target, a.cash_target), ("WEAK_BULL", 0.5, 0.5))

    def test_strong_bear_is_capped_at_75_percent_sqqq(self):
        a = _alloc(close=90.0, sma50=95.0, roc=-4.0, atr=0.02)
        self.assertEqual((a.state, a.tqqq_target, a.sqqq_target, a.cash_target), ("STRONG_BEAR", 0.0, 0.75, 0.25))

    def test_extreme_bear_takes_priority_and_is_full_sqqq(self):
        a = _alloc(close=90.0, sma50=95.0, roc=-4.0, atr=0.035)
        self.assertEqual((a.state, a.sqqq_target, a.cash_target), ("EXTREME_BEAR", 1.0, 0.0))

    def test_bear_recovery_is_cash(self):
        a = _alloc(close=90.0, sma50=95.0, roc=4.0, atr=0.02)
        self.assertEqual((a.state, a.tqqq_target, a.sqqq_target, a.cash_target), ("BEAR_RECOVERY", 0.0, 0.0, 1.0))

    def test_bear_without_confirmed_trend_is_cash(self):
        a = _alloc(close=90.0, sma50=105.0, roc=-4.0, atr=0.02)
        self.assertEqual((a.state, a.cash_target), ("BEAR_CASH", 1.0))

    def test_labels(self):
        a = _alloc(roc=12.0, atr=0.01)
        self.assertEqual((a.regime, a.trend, a.momentum, a.volatility), ("BULL", "STRONG", "STRONG", "LOW"))
        b = _alloc(close=90.0, sma50=95.0, roc=-1.0, atr=0.03)
        self.assertEqual((b.regime, b.momentum, b.volatility), ("BEAR", "WEAK", "HIGH"))

    def test_missing_indicator_is_unknown_and_cash(self):
        a = allocate_from_indicators(None, 100.0, np.nan, 100.0, 1.0, 0.01, CFG)
        self.assertEqual((a.state, a.cash_target, a.tqqq_target, a.sqqq_target), ("UNKNOWN", 1.0, 0.0, 0.0))

    def test_short_history_defaults_to_cash(self):
        a = evaluate_position(_ohlcv([100.0] * 30))
        self.assertEqual((a.state, a.cash_target), ("UNKNOWN", 1.0))


class TestOverlays(unittest.TestCase):
    def _status(self, alloc, name):
        return next(o["status"] for o in alloc.overlays if o["name"] == name)

    def test_breadth_below_threshold_halves_long(self):
        a = _alloc(breadth_pct=30.0)
        self.assertEqual((a.tqqq_target, a.cash_target), (0.5, 0.5))
        self.assertEqual(self._status(a, "breadth"), "applied")

    def test_breadth_at_threshold_does_not_trigger(self):
        a = _alloc(breadth_pct=35.0)
        self.assertEqual(a.tqqq_target, 1.0)
        self.assertEqual(self._status(a, "breadth"), "not_triggered")

    def test_vix_above_threshold_halves_long(self):
        a = _alloc(vix=36.0)
        self.assertEqual(a.tqqq_target, 0.5)
        self.assertEqual(self._status(_alloc(vix=35.0), "vix"), "not_triggered")

    def test_overlays_compound_in_order(self):
        a = _alloc(breadth_pct=20.0, vix=40.0, drawdown_multiplier=0.75)
        self.assertAlmostEqual(a.tqqq_target, 1.0 * 0.5 * 0.5 * 0.75)
        self.assertEqual([o["name"] for o in a.overlays], ["breadth", "vix", "drawdown", "roc_accel"])

    def test_breadth_and_vix_do_not_reduce_short(self):
        a = _alloc(close=90.0, sma50=95.0, roc=-4.0, atr=0.02, breadth_pct=10.0, vix=50.0)
        self.assertEqual(a.sqqq_target, 0.75)

    def test_drawdown_reduces_short_too(self):
        a = _alloc(close=90.0, sma50=95.0, roc=-4.0, atr=0.02, drawdown_multiplier=0.5)
        self.assertAlmostEqual(a.sqqq_target, 0.375)

    def test_missing_inputs_are_unavailable_not_passing(self):
        a = _alloc()
        self.assertEqual(self._status(a, "breadth"), "unavailable")
        self.assertEqual(self._status(a, "vix"), "unavailable")
        self.assertEqual(self._status(a, "drawdown"), "not_applicable")

    def test_drawdown_level_latches_until_new_high(self):
        level, peak = update_drawdown_level(100.0, 100.0, 1.0, CFG)
        self.assertEqual((level, peak), (1.0, 100.0))
        level, peak = update_drawdown_level(89.0, peak, level, CFG)
        self.assertEqual(level, 0.75)
        level, peak = update_drawdown_level(84.0, peak, level, CFG)
        self.assertEqual(level, 0.5)
        level, peak = update_drawdown_level(95.0, peak, level, CFG)
        self.assertEqual((level, peak), (0.5, 100.0))
        level, peak = update_drawdown_level(101.0, peak, level, CFG)
        self.assertEqual((level, peak), (1.0, 101.0))


class TestRocAccelOverlay(unittest.TestCase):
    """ROC acceleration / deceleration overlay (dV/dt logic from the framework image)."""

    # Explicit config: window=3 so warm-up is short in tests; min_roc=5.0, min_change=1.0 are defaults.
    _ACCEL_CFG = PositionTradingConfig(
        use_roc_accel=True, roc_accel_window=3, roc_accel_trim=0.6,
        roc_accel_min_roc=5.0, roc_accel_min_change=1.0,
    )

    def _status(self, alloc, name):
        return next(o["status"] for o in alloc.overlays if o["name"] == name)

    def _detail(self, alloc, name):
        return next(o["detail"] for o in alloc.overlays if o["name"] == name)

    def _a(self, roc_pct, roc_change, **kw):
        """Helper: bull state (above 200d SMA, strong trend, low ATR) with given roc/roc_change."""
        return allocate_from_indicators(
            pd.Timestamp("2024-01-02"), 110.0, 100.0, 105.0, roc_pct, 0.015,
            self._ACCEL_CFG, roc_change=roc_change, **kw,
        )

    def test_disabled_by_default(self):
        a = _alloc()
        self.assertEqual(self._status(a, "roc_accel"), "disabled")

    def test_roc_change_column_in_indicators(self):
        """compute_indicators always produces ROC_CHANGE regardless of config."""
        from position_trading_strategy import compute_indicators
        closes = [100.0 + 0.3 * i for i in range(260)]
        ndx = pd.DataFrame({"Close": closes, "High": [c + 1 for c in closes], "Low": [c - 1 for c in closes]})
        # Default config: roc_period=20, roc_accel_window=10.
        # ROC valid from index 20; ROC.diff(10) valid from index 30 (needs ROC[k] and ROC[k-10]).
        ind = compute_indicators(ndx)
        self.assertIn("ROC_CHANGE", ind.columns)
        self.assertTrue(ind["ROC_CHANGE"].iloc[:30].isna().all())
        self.assertFalse(pd.isna(ind["ROC_CHANGE"].iloc[30]))

    def test_deceleration_trims_tqqq(self):
        """EXHAUSTION_WARNING fires when ROC > min_roc AND |ROC_CHANGE| > min_change."""
        # ROC=8% (above 5% floor), ROC_CHANGE=-1.5pp (exceeds 1pp magnitude floor)
        a = self._a(roc_pct=8.0, roc_change=-1.5)
        self.assertEqual(self._status(a, "roc_accel"), "applied")
        self.assertAlmostEqual(a.tqqq_target, 1.0 * 0.6)
        self.assertIn("EXHAUSTION_WARNING", self._detail(a, "roc_accel"))

    def test_magnitude_floor_suppresses_small_deceleration(self):
        """ROC_CHANGE=-0.5pp (below 1pp threshold) → not_triggered, no trim."""
        a = self._a(roc_pct=8.0, roc_change=-0.5)
        self.assertEqual(self._status(a, "roc_accel"), "not_triggered")
        self.assertAlmostEqual(a.tqqq_target, 1.0)

    def test_min_roc_suppresses_near_zero_momentum(self):
        """ROC=3% (below 5% min_roc) → not_triggered even with large deceleration."""
        a = self._a(roc_pct=3.0, roc_change=-5.0)
        self.assertEqual(self._status(a, "roc_accel"), "not_triggered")
        self.assertIn("min_roc", self._detail(a, "roc_accel"))

    def test_exactly_at_min_roc_boundary_is_not_triggered(self):
        """ROC=5.0 is at the threshold (<=), so no trim."""
        a = self._a(roc_pct=5.0, roc_change=-2.0)
        self.assertEqual(self._status(a, "roc_accel"), "not_triggered")

    def test_acceleration_does_not_trim(self):
        """CONFIRM_MOMENTUM: ROC above floor, change is positive → no trim."""
        a = self._a(roc_pct=8.0, roc_change=+0.8)
        self.assertEqual(self._status(a, "roc_accel"), "not_triggered")
        self.assertAlmostEqual(a.tqqq_target, 1.0)
        self.assertIn("CONFIRM_MOMENTUM", self._detail(a, "roc_accel"))

    def test_decel_only_in_bull_territory(self):
        """ROC ≤ 0 → not_triggered; state machine already handles bear states."""
        a = allocate_from_indicators(
            pd.Timestamp("2024-01-02"), 90.0, 100.0, 95.0, -3.0, 0.02,
            self._ACCEL_CFG, roc_change=-2.0,
        )
        self.assertEqual(self._status(a, "roc_accel"), "not_triggered")

    def test_missing_roc_change_is_unavailable(self):
        """roc_change=None → unavailable (checked before min_roc filter)."""
        a = allocate_from_indicators(
            pd.Timestamp("2024-01-02"), 110.0, 100.0, 105.0, 8.0, 0.015,
            self._ACCEL_CFG, roc_change=None,
        )
        self.assertEqual(self._status(a, "roc_accel"), "unavailable")

    def test_decel_compounds_with_other_overlays(self):
        """Deceleration trim stacks on top of breadth and VIX reductions."""
        # ROC=8%>5%, ROC_CHANGE=-1.5pp > 1pp threshold → all three overlays + accel fire
        a = self._a(roc_pct=8.0, roc_change=-1.5, breadth_pct=20.0, vix=40.0)
        # strong_bull=1.0, breadth×0.5=0.5, vix×0.5=0.25, roc_accel×0.6=0.15
        self.assertAlmostEqual(a.tqqq_target, 1.0 * 0.5 * 0.5 * 0.6)

    def test_evaluate_position_passes_roc_change(self):
        """evaluate_position extracts ROC_CHANGE and surfaces it in indicators."""
        from position_trading_strategy import compute_indicators, evaluate_position
        closes = [100.0 + 0.3 * i for i in range(260)]
        ndx = pd.DataFrame({"Close": closes, "High": [c + 1 for c in closes], "Low": [c - 1 for c in closes]})
        a = evaluate_position(ndx, cfg=self._ACCEL_CFG)
        self.assertIn("roc_change", a.indicators)


class TestSeriesEvaluation(unittest.TestCase):
    def test_uptrend_series_is_strong_bull(self):
        a = evaluate_position(_ohlcv([100.0 + 0.5 * i for i in range(320)]))
        self.assertEqual((a.state, a.tqqq_target), ("STRONG_BULL", 1.0))

    def test_volatile_downtrend_is_extreme_bear(self):
        a = evaluate_position(_ohlcv([400.0 - 0.5 * i for i in range(320)], spread=0.03))
        self.assertEqual((a.state, a.sqqq_target), ("EXTREME_BEAR", 1.0))

    def test_indicators_are_causal(self):
        df = _ohlcv([100.0 + 0.5 * i + (i % 7) for i in range(320)])
        full = compute_indicators(df)
        prefix = compute_indicators(df.iloc[:260])
        pd.testing.assert_frame_equal(full.iloc[:260], prefix)

    def test_vix_alignment_rejects_stale_values(self):
        index = pd.DatetimeIndex(["2024-01-10", "2024-02-20"])
        vix = pd.Series([20.0], index=pd.DatetimeIndex(["2024-01-09"]))
        aligned = align_close_to_index(vix, index)
        self.assertEqual(aligned.iloc[0], 20.0)
        self.assertTrue(np.isnan(aligned.iloc[1]))

    def test_vix_alignment_ignores_intraday_timestamp_offsets(self):
        index = pd.DatetimeIndex(["2024-01-10 05:00:00"])
        vix = pd.Series([22.0], index=pd.DatetimeIndex(["2024-01-10 06:00:00"]))
        self.assertEqual(align_close_to_index(vix, index).iloc[0], 22.0)


class TestBacktest(unittest.TestCase):
    def setUp(self):
        wiggle = [(i % 5) * 0.3 for i in range(420)]
        self.df = _ohlcv([100.0 + 0.4 * i + w for i, w in enumerate(wiggle)])

    def test_prefix_results_do_not_depend_on_future_bars(self):
        full = run_position_backtest(self.df, initial_capital=10_000)
        prefix = run_position_backtest(self.df.iloc[:360], initial_capital=10_000)
        overlap = prefix.equity_curve.index
        np.testing.assert_allclose(
            full.equity_curve.loc[overlap, "Equity"].to_numpy(), prefix.equity_curve["Equity"].to_numpy()
        )

    def test_execution_delay_shifts_held_weights(self):
        delayed = run_position_backtest(self.df, execution_delay_bars=1).equity_curve
        immediate = run_position_backtest(self.df, execution_delay_bars=0).equity_curve
        np.testing.assert_allclose(delayed["TQQQ"].iloc[2:].to_numpy(), immediate["TQQQ"].iloc[1:-1].to_numpy())

    def test_proxy_and_unavailable_filters_are_disclosed(self):
        result = run_position_backtest(self.df)
        text = " ".join(result.assumptions).lower()
        self.assertIn("proxy", text)
        self.assertIn("breadth filter not applied", text)
        self.assertIn("vix filter not applied", text)
        self.assertEqual(len(result.parameter_hash), 12)
        self.assertIn("STRONG_BULL", result.state_days)

    def test_costs_only_charge_etf_trades(self):
        result = run_position_backtest(self.df, commission_pct=0.0, slippage_pct=0.0)
        self.assertGreaterEqual(result.final_equity, run_position_backtest(self.df).final_equity)

    def test_insufficient_history_raises(self):
        with self.assertRaises(ValueError):
            run_position_backtest(_ohlcv([100.0] * 100))


class TestRealEtfBacktest(unittest.TestCase):
    def setUp(self):
        wiggle = [(i % 5) * 0.3 for i in range(420)]
        self.ndx = _ohlcv([100.0 + 0.4 * i + w for i, w in enumerate(wiggle)])
        ret = self.ndx["Close"].pct_change().fillna(0.0)
        self.first_etf = 300
        sl = slice(self.first_etf, None)
        self.tqqq = self._etf(3.0 * ret, sl)
        self.sqqq = self._etf(-3.0 * ret, sl)

    def _etf(self, returns, sl):
        close = 50.0 * (1.0 + returns.iloc[sl]).cumprod()
        return pd.DataFrame({"Open": close, "High": close, "Low": close, "Close": close, "Volume": 1.0})

    def test_window_starts_where_both_etfs_have_data_and_no_proxy_days(self):
        result = run_position_backtest(self.ndx, self.tqqq, self.sqqq, require_real_etfs=True)
        self.assertGreaterEqual(pd.Timestamp(result.start_date), self.ndx.index[self.first_etf - 1])
        self.assertEqual(result.proxy_fallback_days, 0)
        self.assertGreater(result.real_etf_days, 0)
        self.assertTrue(result.real_etf_mode)

    def test_exact_3x_etfs_reproduce_the_proxy_run(self):
        real = run_position_backtest(self.ndx, self.tqqq, self.sqqq, require_real_etfs=True)
        proxy = run_position_backtest(self.ndx, start_date=real.start_date)
        self.assertEqual(real.start_date, proxy.start_date)
        np.testing.assert_allclose(real.final_equity, proxy.final_equity, rtol=1e-6)

    def test_real_mode_requires_both_etfs(self):
        with self.assertRaises(ValueError):
            run_position_backtest(self.ndx, self.tqqq, None, require_real_etfs=True)

    def test_missing_etf_day_falls_back_and_is_counted(self):
        gappy = self.tqqq.drop(self.tqqq.index[40:50])
        result = run_position_backtest(self.ndx, gappy, self.sqqq, require_real_etfs=True)
        self.assertGreater(result.proxy_fallback_days, 0)

    def test_compare_proxy_to_real(self):
        exact = compare_proxy_to_real(self.ndx, self.tqqq, 3.0)
        self.assertAlmostEqual(exact["daily_return_correlation"], 1.0, places=6)
        self.assertAlmostEqual(exact["real_total_return"], exact["proxy_total_return"], places=6)
        decayed = self.tqqq.copy()
        decayed["Close"] = decayed["Close"] * (0.9995 ** np.arange(len(decayed)))
        worse = compare_proxy_to_real(self.ndx, decayed, 3.0)
        self.assertLess(worse["real_total_return"], worse["proxy_total_return"])


class _FakeResponse:
    def __init__(self, status_code, payload=None):
        self.status_code = status_code
        self._payload = payload or {}

    def json(self):
        return self._payload


class _FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append({"url": url, "params": params, "headers": headers})
        return self.responses.pop(0)


def _bar(day: str, close: float) -> dict:
    ms = int(pd.Timestamp(day, tz="America/New_York").timestamp() * 1000)
    return {"t": ms, "o": close, "h": close + 1, "l": close - 1, "c": close, "v": 1000, "vw": close, "n": 5}


class TestPolygonAndCsv(unittest.TestCase):
    def test_polygon_pagination_cache_and_key_not_in_url(self):
        with TemporaryDirectory() as tmp:
            session = _FakeSession([
                _FakeResponse(200, {"results": [_bar("2024-01-02", 10.0)], "next_url": "https://api.polygon.io/next?cursor=abc"}),
                _FakeResponse(200, {"results": [_bar("2024-01-03", 11.0)]}),
            ])
            provider = PolygonPositionProvider(api_key="SECRET-KEY", cache_dir=Path(tmp), session=session)
            hist = provider.fetch("TQQQ", start="2024-01-01", end="2024-01-31")
            self.assertEqual(list(hist["Close"]), [10.0, 11.0])
            self.assertEqual(list(hist.index), [pd.Timestamp("2024-01-02"), pd.Timestamp("2024-01-03")])
            for call in session.calls:
                self.assertNotIn("SECRET-KEY", call["url"])
                self.assertEqual(call["headers"]["Authorization"], "Bearer SECRET-KEY")
            self.assertEqual(session.calls[0]["params"]["adjusted"], "true")
            again = provider.fetch("TQQQ", start="2024-01-01", end="2024-01-31")
            self.assertEqual(len(session.calls), 2)
            pd.testing.assert_frame_equal(hist, again)

    def test_no_key_raises_without_any_request(self):
        with TemporaryDirectory() as tmp, patch.dict("os.environ", {}, clear=True), \
                patch("dotenv.load_dotenv", return_value=False):
            session = _FakeSession([])
            provider = PolygonPositionProvider(api_key="", cache_dir=Path(tmp), session=session)
            with self.assertRaisesRegex(RuntimeError, "No Polygon API key"):
                provider.fetch("TQQQ")
            self.assertEqual(session.calls, [])

    def test_rejected_key_error_does_not_leak_key(self):
        with TemporaryDirectory() as tmp:
            session = _FakeSession([_FakeResponse(403, {"message": "plan"})])
            provider = PolygonPositionProvider(api_key="SECRET-KEY", cache_dir=Path(tmp), session=session)
            with self.assertRaises(RuntimeError) as ctx:
                provider.fetch("TQQQ", start="2010-01-01")
            self.assertIn("403", str(ctx.exception))
            self.assertNotIn("SECRET-KEY", str(ctx.exception))

    def test_rate_limit_retries_are_bounded(self):
        with TemporaryDirectory() as tmp:
            sleeps = []
            session = _FakeSession([_FakeResponse(429)] * 3)
            provider = PolygonPositionProvider(
                api_key="k", cache_dir=Path(tmp), session=session, sleep=sleeps.append
            )
            with self.assertRaisesRegex(RuntimeError, "HTTP 429|rate limit"):
                provider.fetch("TQQQ", start="2010-01-01")
            self.assertEqual(len(session.calls), 3)
            self.assertEqual(len(sleeps), 2)

    def test_polygon_empty_result_is_an_error(self):
        with TemporaryDirectory() as tmp:
            provider = PolygonPositionProvider(
                api_key="k", cache_dir=Path(tmp), session=_FakeSession([_FakeResponse(200, {"results": []})])
            )
            with self.assertRaisesRegex(RuntimeError, "no daily bars"):
                provider.fetch("TQQQ", start="2010-01-01")

    def test_massive_csv_download_is_loaded(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "tqqq.csv"
            bars = [_bar("2024-01-02", 10.0), _bar("2024-01-03", 11.5)]
            pd.DataFrame(bars).to_csv(path, index=False)
            frame = load_ohlcv_csv(path)
            self.assertEqual(list(frame["Close"]), [10.0, 11.5])
            self.assertEqual(frame.index[0], pd.Timestamp("2024-01-02"))

    def test_polygon_bars_stamped_0200_utc_keep_their_session_date(self):
        def bar_at(utc_text: str, close: float) -> dict:
            ms = int(pd.Timestamp(utc_text, tz="UTC").timestamp() * 1000)
            return {"t": ms, "o": close, "h": close, "l": close, "c": close, "v": 1}

        with TemporaryDirectory() as tmp:
            session = _FakeSession([_FakeResponse(200, {"results": [
                bar_at("2026-12-04 05:00", 49.39),   # midnight New York (winter)
                bar_at("2026-12-07 02:00", 47.02),   # newer 02:00 UTC stamp
                bar_at("2026-06-08 04:00", 30.0),    # midnight New York (summer)
            ]})])
            hist = PolygonPositionProvider(api_key="k", cache_dir=Path(tmp), session=session).fetch("TQQQ", start="2026-01-01")
            self.assertEqual(
                sorted(str(d.date()) for d in hist.index), ["2026-06-08", "2026-12-04", "2026-12-07"]
            )

    def test_csv_with_plain_dates_is_not_shifted(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "own.csv"
            pd.DataFrame({"Date": ["2024-01-02", "2024-01-03"], "Open": [1.0, 2.0], "High": [1.0, 2.0],
                          "Low": [1.0, 2.0], "Close": [1.5, 2.5], "Volume": [1, 2]}).to_csv(path, index=False)
            self.assertEqual([str(d.date()) for d in load_ohlcv_csv(path).index], ["2024-01-02", "2024-01-03"])

    def test_csv_missing_close_column_is_rejected(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.csv"
            pd.DataFrame({"t": [1], "o": [1.0], "h": [1.0], "l": [1.0]}).to_csv(path, index=False)
            with self.assertRaisesRegex(ValueError, "close"):
                load_ohlcv_csv(path)

    def test_yahoo_cache_files_are_separate_per_period(self):
        with TemporaryDirectory() as tmp:
            provider = YahooPositionProvider(Path(tmp))
            self.assertNotEqual(provider._cache_path("TQQQ", "5d"), provider._cache_path("TQQQ", "max"))
            self.assertEqual(provider._cache_path("^NDX", "max").name, "INDEX_NDX.csv")


class TestSessionState(unittest.TestCase):
    def _ts(self, hh_mm: str, weekday: int = 1) -> pd.Timestamp:
        """Build an ET timestamp for a given HH:MM on a given weekday (0=Mon)."""
        h, m = map(int, hh_mm.split(":"))
        base = pd.Timestamp("2026-12-07", tz="America/New_York")  # Monday
        return base + pd.Timedelta(days=weekday) + pd.Timedelta(hours=h, minutes=m)

    def test_pre_market_is_closed(self):
        self.assertEqual(session_state(self._ts("09:00")), "closed")

    def test_open_session(self):
        self.assertEqual(session_state(self._ts("12:00")), "open")

    def test_near_close_window(self):
        self.assertEqual(session_state(self._ts("15:45")), "near_close")

    def test_post_market_is_closed(self):
        self.assertEqual(session_state(self._ts("17:00")), "closed")

    def test_exactly_at_open_boundary(self):
        self.assertEqual(session_state(self._ts("09:30")), "open")

    def test_exactly_at_near_close_boundary(self):
        self.assertEqual(session_state(self._ts("15:30")), "near_close")

    def test_exactly_at_post_close_boundary(self):
        self.assertEqual(session_state(self._ts("16:10")), "closed")

    def test_saturday_is_closed(self):
        self.assertEqual(session_state(self._ts("12:00", weekday=5)), "closed")

    def test_sunday_is_closed(self):
        self.assertEqual(session_state(self._ts("12:00", weekday=6)), "closed")

    def _hist(self, *dates) -> pd.DataFrame:
        idx = pd.DatetimeIndex([pd.Timestamp(d) for d in dates])
        df = pd.DataFrame({"Open": 1.0, "High": 1.0, "Low": 1.0, "Close": 1.0, "Volume": 1}, index=idx)
        return df

    def test_drop_today_when_session_open(self):
        today = pd.Timestamp.today().normalize()
        hist = self._hist("2026-12-15", str(today.date()))
        result = _maybe_drop_today(hist, "open")
        self.assertNotIn(today, result.index)
        self.assertEqual(len(result), 1)

    def test_keep_today_when_near_close(self):
        today = pd.Timestamp.today().normalize()
        hist = self._hist("2026-12-15", str(today.date()))
        result = _maybe_drop_today(hist, "near_close")
        self.assertIn(today, result.index)

    def test_keep_today_when_session_closed(self):
        today = pd.Timestamp.today().normalize()
        hist = self._hist("2026-12-15", str(today.date()))
        result = _maybe_drop_today(hist, "closed")
        self.assertIn(today, result.index)

    def test_near_close_ok_flag_keeps_today_even_in_open_session(self):
        today = pd.Timestamp.today().normalize()
        hist = self._hist("2026-12-15", str(today.date()))
        result = _maybe_drop_today(hist, "open", near_close_ok=True)
        self.assertIn(today, result.index)

    def test_fetch_drops_today_during_open_session(self):
        today = pd.Timestamp.today().normalize()
        yesterday = today - pd.Timedelta(days=1)

        def fake_history(*_, **__):
            df = self._hist(str(yesterday.date()), str(today.date()))
            df.columns.name = None
            return df

        with TemporaryDirectory() as tmp:
            provider = YahooPositionProvider(Path(tmp))
            with patch("yfinance.Ticker") as mock_ticker:
                mock_ticker.return_value.history.side_effect = fake_history
                with patch("position_trading_provider.session_state", return_value="open"):
                    result = provider.fetch("TQQQ")
            self.assertNotIn(today, result.index)
            self.assertIn(yesterday, result.index)

    @unittest.skipIf(pd.Timestamp.today().dayofweek >= 5, "post-close refresh applies on weekdays only")
    def test_fetch_post_close_refresh_when_cache_behind_today(self):
        """After the session closes on a weekday, a stale cache missing today forces a refresh."""
        today = pd.Timestamp.today().normalize()
        yesterday = today - pd.Timedelta(days=1)

        def fake_history(*_, **__):
            return self._hist(str(yesterday.date()), str(today.date()))

        with TemporaryDirectory() as tmp:
            provider = YahooPositionProvider(Path(tmp), max_age_hours=12.0)
            # Seed cache with only yesterday — simulates a mid-session fetch that dropped today
            self._hist(str(yesterday.date())).to_csv(provider._cache_path("TQQQ"))

            with patch("yfinance.Ticker") as mock_ticker, \
                 patch("position_trading_provider.session_state", return_value="closed"):
                mock_ticker.return_value.history.side_effect = fake_history
                result = provider.fetch("TQQQ")

        # closed-state: today's final bar must now be present
        self.assertIn(today, result.index)


class TestResearchAnalytics(unittest.TestCase):
    @staticmethod
    def _series(values, start="2024-01-01"):
        return pd.Series(values, index=pd.date_range(start, periods=len(values), freq="B"), dtype=float)

    def test_drawdown_episodes_depth_recovery_and_open_episode(self):
        result = drawdown_episodes(self._series([100, 110, 99, 105, 110, 120, 90, 95]))
        self.assertTrue(result["available"])
        depths = [round(e["depth"], 4) for e in result["episodes"]]
        self.assertEqual(depths, [-0.25, -0.1])
        first, second = result["episodes"][1], result["episodes"][0]
        self.assertTrue(first["recovered"])
        self.assertEqual((first["bars_peak_to_trough"], first["bars_peak_to_recovery"]), (1, 3))
        self.assertFalse(second["recovered"])
        self.assertEqual(result["open_episode"]["depth"], second["depth"])

    def test_open_drawdown_is_reported_even_outside_top_n(self):
        result = drawdown_episodes(self._series([100, 150, 60, 150, 148]), top_n=1)
        self.assertEqual(len(result["episodes"]), 1)
        self.assertAlmostEqual(result["episodes"][0]["depth"], -0.6)
        self.assertIsNotNone(result["open_episode"])
        self.assertAlmostEqual(result["open_episode"]["depth"], 148 / 150 - 1.0)

    def test_invalid_equity_is_unavailable_not_zero(self):
        for bad in ([100.0, float("nan"), 101.0], [100.0, -5.0, 101.0], [100.0]):
            self.assertFalse(drawdown_episodes(self._series(bad))["available"])
        self.assertFalse(drawdown_episodes(None)["available"])

    def test_rolling_windows_compare_with_benchmark(self):
        idx = pd.date_range("2018-01-01", "2025-12-31", freq="B")
        strat = pd.Series(100.0 * (1.0004 ** np.arange(len(idx))), index=idx)
        bench = pd.Series(100.0 * (1.0002 ** np.arange(len(idx))), index=idx)
        result = rolling_window_stats(strat, bench, window_months=36, step_months=12)
        self.assertTrue(result["available"])
        self.assertGreaterEqual(result["summary"]["windows"], 4)
        self.assertEqual(result["summary"]["pct_beating_benchmark"], 1.0)
        self.assertEqual(result["summary"]["pct_positive"], 1.0)
        self.assertFalse(rolling_window_stats(strat, None)["available"])

    def test_rolling_windows_unavailable_when_history_is_shorter_than_window(self):
        short = self._series(np.linspace(100, 110, 200))
        self.assertFalse(rolling_window_stats(short, short, window_months=36)["available"])

    def test_period_split_shares_the_boundary_bar(self):
        equity = self._series(100.0 * (1.001 ** np.arange(100)))
        split = period_split(equity, equity, fraction=0.7)
        self.assertTrue(split["available"])
        self.assertEqual(split["earlier"]["strategy"]["end"], split["later"]["strategy"]["start"])
        self.assertFalse(period_split(equity.iloc[:10], equity.iloc[:10])["available"])

    def test_strategy_decay_flags_a_collapse_and_needs_enough_data(self):
        baseline = np.tile([0.010, -0.004], 400)           # steady, positive Sharpe
        recent = np.tile([-0.005, 0.003], 126)             # negative mean
        equity = self._series(100.0 * np.cumprod(1.0 + np.concatenate([baseline, recent])))
        flagged = strategy_decay(equity)
        self.assertTrue(flagged["available"])
        self.assertEqual(flagged["status"], "flagged")
        steady = self._series(100.0 * np.cumprod(1.0 + np.tile([0.010, -0.004], 600)))
        self.assertEqual(strategy_decay(steady)["status"], "ok")
        self.assertEqual(strategy_decay(self._series(np.linspace(100, 120, 100)))["status"], "insufficient_data")

    def test_build_analytics_uses_ndx_column(self):
        idx = pd.date_range("2018-01-01", "2025-12-31", freq="B")
        curve = pd.DataFrame({
            "Equity": 100.0 * (1.0004 ** np.arange(len(idx))),
            "NDX": 100.0 * (1.0002 ** np.arange(len(idx))),
        }, index=idx)
        analytics = build_analytics(curve)
        self.assertTrue(analytics["available"])
        self.assertTrue(analytics["rolling_windows"]["available"])
        self.assertFalse(build_analytics(pd.DataFrame())["available"])

    def test_backtest_curve_carries_the_ndx_benchmark(self):
        wiggle = [(i % 5) * 0.3 for i in range(420)]
        df = _ohlcv([100.0 + 0.4 * i + w for i, w in enumerate(wiggle)])
        curve = run_position_backtest(df).equity_curve
        self.assertIn("NDX", curve.columns)
        self.assertAlmostEqual(float(curve["NDX"].iloc[0]), 100_000.0)


class TestPaperAccount(unittest.TestCase):
    def setUp(self):
        self.ndx = _ohlcv([100.0 + 0.5 * i for i in range(340)])
        self.prices = {"TQQQ": 50.0, "SQQQ": 25.0}

    def test_first_step_buys_the_target_and_never_goes_negative_on_cash(self):
        account, allocation, applied = step_account(new_account(100_000.0), self.ndx.iloc[:320], self.prices)
        self.assertTrue(applied)
        self.assertEqual(allocation.state, "STRONG_BULL")
        self.assertEqual(account["shares"], {"TQQQ": 1997, "SQQQ": 0})
        self.assertGreaterEqual(account["cash"], 0.0)
        nav = account["history"][-1]["nav"]
        self.assertLess(nav, 100_000.0)                      # costs were charged
        self.assertAlmostEqual(nav, 100_000.0 - 1997 * 50.0 * 0.0015, places=4)
        self.assertEqual(account["last_date"], str(self.ndx.index[319].date()))

    def test_repeating_the_same_date_changes_nothing(self):
        first, _, _ = step_account(new_account(), self.ndx.iloc[:320], self.prices)
        again, _, applied = step_account(first, self.ndx.iloc[:320], self.prices)
        self.assertFalse(applied)
        self.assertEqual(again, first)

    def test_earlier_date_and_bad_prices_are_refused(self):
        first, _, _ = step_account(new_account(), self.ndx.iloc[:320], self.prices)
        with self.assertRaises(PaperAccountError):
            step_account(first, self.ndx.iloc[:300], self.prices)
        for bad in ({"TQQQ": 50.0}, {"TQQQ": float("nan"), "SQQQ": 25.0}, {"TQQQ": 0.0, "SQQQ": 25.0}):
            with self.assertRaises(PaperAccountError):
                step_account(new_account(), self.ndx.iloc[:320], bad)

    def test_drawdown_protection_uses_account_nav_and_releases_at_a_new_high(self):
        account, _, _ = step_account(new_account(100_000.0), self.ndx.iloc[:320], self.prices)
        crashed, allocation, _ = step_account(account, self.ndx.iloc[:330], {"TQQQ": 40.0, "SQQQ": 25.0})
        self.assertEqual(crashed["drawdown_level"], 0.5)
        self.assertAlmostEqual(allocation.tqqq_target, 0.5)
        self.assertLess(crashed["shares"]["TQQQ"], account["shares"]["TQQQ"])
        recovered, allocation, _ = step_account(crashed, self.ndx, {"TQQQ": 80.0, "SQQQ": 25.0})
        self.assertEqual(recovered["drawdown_level"], 1.0)
        self.assertAlmostEqual(allocation.tqqq_target, 1.0)
        self.assertGreater(recovered["peak_nav"], 100_000.0)

    def test_ledger_round_trip_and_version_check(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "nested" / "account.json"
            account, _, _ = step_account(new_account(), self.ndx.iloc[:320], self.prices)
            save_account(account, path)
            self.assertEqual(load_account(path), account)
            self.assertEqual(list(path.parent.glob("*.tmp")), [])
            self.assertIsNone(load_account(Path(tmp) / "missing.json"))
            path.write_text('{"version": 99}', encoding="utf-8")
            with self.assertRaises(PaperAccountError):
                load_account(path)

    def test_prices_on_date_requires_an_exact_bar(self):
        frame = pd.DataFrame({"Close": [10.0, 11.0]}, index=pd.to_datetime(["2024-01-02", "2024-01-03"]))
        self.assertEqual(prices_on_date("2024-01-03", {"TQQQ": frame, "SQQQ": frame}), {"TQQQ": 11.0, "SQQQ": 11.0})
        with self.assertRaises(PaperAccountError):
            prices_on_date("2024-01-04", {"TQQQ": frame, "SQQQ": frame})
        with self.assertRaises(PaperAccountError):
            prices_on_date("2024-01-03", {"TQQQ": frame})

    def test_summary_reports_drawdown_from_peak(self):
        account, _, _ = step_account(new_account(100_000.0), self.ndx.iloc[:320], self.prices)
        summary = account_summary(account)
        self.assertEqual(summary["steps"], 1)
        self.assertLess(summary["current_drawdown"], 0.0)


class TestExecutionAndProvider(unittest.TestCase):
    def test_share_delta_calculation(self):
        deltas = calculate_share_deltas(
            account_value=100_000,
            prices={"TQQQ": 50.0, "SQQQ": 25.0},
            weights={"TQQQ": 0.7, "SQQQ": 0.2, "CASH": 0.1},
            current_shares={"TQQQ": 100, "SQQQ": 500},
        )
        by_symbol = {d.symbol: d for d in deltas}
        self.assertEqual((by_symbol["TQQQ"].target_shares, by_symbol["TQQQ"].delta_shares), (1400, 1300))
        self.assertEqual((by_symbol["SQQQ"].target_shares, by_symbol["SQQQ"].delta_shares), (800, 300))

    def test_live_execution_disabled_by_default(self):
        allowed, reason = validate_execution_config(ExecutionConfig())
        self.assertTrue(allowed)
        self.assertIn("No live", reason)
        self.assertFalse(validate_execution_config(ExecutionConfig(mode="live"))[0])

    def test_normalize_us_history_aligns_dates(self):
        df = pd.DataFrame(
            {"Open": [1.0], "High": [2.0], "Low": [0.5], "Close": [1.5], "Volume": [10]},
            index=pd.to_datetime(["2024-01-01 05:00:00"]),
        )
        out = normalize_us_history(df)
        self.assertEqual(list(out.columns), ["Open", "High", "Low", "Close", "Volume"])
        self.assertEqual(out.index[0], pd.Timestamp("2024-01-01"))


class TestPositionTradingScreener(unittest.TestCase):
    @patch("position_trading_screener.subprocess.run")
    def test_fixed_dry_run_command(self, mock_run):
        mock_run.return_value.returncode = 0
        mock_run.return_value.stdout = '{"ok": true}'
        mock_run.return_value.stderr = ""

        result = run_position_command(backtest=False)

        command = mock_run.call_args.args[0]
        self.assertEqual(command[-3:], ["--once", "--mode", "dry_run"])
        self.assertNotIn("--backtest", command)
        self.assertTrue(result["ok"])

    @patch("position_trading_screener.subprocess.run")
    def test_fixed_backtest_command(self, mock_run):
        mock_run.return_value.returncode = 0
        mock_run.return_value.stdout = '{"backtest": {"cagr": 0.1}}'
        mock_run.return_value.stderr = ""

        result = run_position_command(backtest=True)

        command = mock_run.call_args.args[0]
        self.assertEqual(command[-4:], ["--once", "--backtest", "--mode", "dry_run"])
        self.assertTrue(result["ok"])

    @patch("position_trading_screener.subprocess.run")
    def test_breadth_is_passed_only_when_given_and_validated(self, mock_run):
        mock_run.return_value.returncode = 0
        mock_run.return_value.stdout = "{}"
        mock_run.return_value.stderr = ""

        run_position_command(breadth_pct=30.0)
        self.assertEqual(mock_run.call_args.args[0][-2:], ["--breadth-pct", "30"])
        with self.assertRaises(ValueError):
            run_position_command(breadth_pct=150.0)

    @patch("position_trading_screener.subprocess.run")
    def test_real_etf_command_and_source_are_validated(self, mock_run):
        mock_run.return_value.returncode = 0
        mock_run.return_value.stdout = "{}"
        mock_run.return_value.stderr = ""

        run_position_command(real_etfs=True)
        self.assertEqual(mock_run.call_args.args[0][-4:], ["--once", "--real-etfs", "--mode", "dry_run"])
        run_position_command(real_etfs=True, etf_source="polygon")
        self.assertEqual(mock_run.call_args.args[0][-2:], ["--etf-source", "polygon"])
        with self.assertRaises(ValueError):
            run_position_command(real_etfs=True, etf_source="curl http://evil")

    @patch("position_trading_screener.subprocess.run")
    def test_paper_step_command_is_fixed_and_not_combinable(self, mock_run):
        mock_run.return_value.returncode = 0
        mock_run.return_value.stdout = "{}"
        mock_run.return_value.stderr = ""

        run_position_command(paper_step=True)
        self.assertEqual(mock_run.call_args.args[0][-4:], ["--once", "--mode", "dry_run", "--paper-step"])
        with self.assertRaises(ValueError):
            run_position_command(paper_step=True, backtest=True)

    @patch("position_trading_screener.subprocess.run")
    def test_command_failure_is_not_silent(self, mock_run):
        mock_run.return_value.returncode = 2
        mock_run.return_value.stdout = ""
        mock_run.return_value.stderr = "provider unavailable"

        result = run_position_command(backtest=False)

        self.assertFalse(result["ok"])
        self.assertIn("provider unavailable", result["stderr"])


if __name__ == "__main__":
    unittest.main()
