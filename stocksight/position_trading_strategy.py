"""
Systematic NDX / TQQQ / SQQQ position-trading engine (v2.0).

Regime -> momentum -> volatility sizing, then three overlays applied in a fixed
order: breadth, VIX, strategy-drawdown.  Provider-independent: every input is a
DataFrame/Series/float so tests and the CLI/UI share the same code.

A missing input (breadth, VIX, equity history) is *unknown*: the overlay is
reported as unavailable and never counted as a pass or a trigger.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass, field
from typing import Any, Optional

import numpy as np
import pandas as pd

STATE_UNKNOWN = "UNKNOWN"
STATE_STRONG_BULL = "STRONG_BULL"
STATE_MODERATE_BULL = "MODERATE_BULL"
STATE_WEAK_BULL = "WEAK_BULL"
STATE_EXTREME_BEAR = "EXTREME_BEAR"
STATE_STRONG_BEAR = "STRONG_BEAR"
STATE_BEAR_RECOVERY = "BEAR_RECOVERY"
STATE_BEAR_CASH = "BEAR_CASH"


@dataclass(frozen=True)
class PositionTradingConfig:
    """Central parameter set. Change only as an explicit revision (new hash)."""

    ma_regime: int = 200
    ma_trend: int = 50
    roc_period: int = 20
    atr_period: int = 20
    roc_strong_pct: float = 10.0
    atr_low: float = 0.015
    atr_high: float = 0.025
    atr_extreme: float = 0.03
    strong_bull_target: float = 1.0
    moderate_bull_target: float = 0.75
    weak_bull_target: float = 0.5
    strong_bear_target: float = 0.75
    extreme_bear_target: float = 1.0
    breadth_min_pct: float = 35.0
    breadth_multiplier: float = 0.5
    vix_threshold: float = 35.0
    vix_multiplier: float = 0.5
    drawdown_level_1: float = 0.10
    drawdown_multiplier_1: float = 0.75
    drawdown_level_2: float = 0.15
    drawdown_multiplier_2: float = 0.50
    # ROC acceleration/deceleration overlay (disabled by default).
    # Fires only when ALL three conditions hold simultaneously:
    #   ROC > roc_accel_min_roc        (momentum is meaningfully positive, not near zero)
    #   ROC_CHANGE < -roc_accel_min_change  (deceleration is large enough to be a signal)
    #   tqqq > 0                       (long exposure exists to trim)
    # Then multiplies TQQQ by roc_accel_trim (< 1) to take profits early.
    use_roc_accel: bool = False
    roc_accel_window: int = 10          # days over which ROC change is measured (longer = less noise)
    roc_accel_trim: float = 0.6         # TQQQ multiplier when EXHAUSTION_WARNING fires
    roc_accel_min_roc: float = 5.0      # minimum ROC level (pp) — ignore near-zero momentum
    roc_accel_min_change: float = 1.0   # minimum |ROC_CHANGE| (pp) — ignore small wobbles

    def parameter_hash(self) -> str:
        payload = json.dumps(asdict(self), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class PositionAllocation:
    date: Optional[pd.Timestamp]
    state: str
    regime: str
    trend: str
    momentum: str
    volatility: str
    base_tqqq: float
    base_sqqq: float
    tqqq_target: float
    sqqq_target: float
    cash_target: float
    indicators: dict[str, Optional[float]] = field(default_factory=dict)
    overlays: list[dict[str, str]] = field(default_factory=list)
    reasoning: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["date"] = str(self.date) if self.date is not None else None
        return out


def _finite(value: Any) -> bool:
    try:
        return value is not None and math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def _bounded(value: float) -> float:
    if not _finite(value):
        return 0.0
    return max(0.0, min(1.0, float(value)))


def _close_series(ndx: pd.DataFrame) -> pd.Series:
    if ndx is None or ndx.empty or "Close" not in ndx.columns:
        return pd.Series(dtype=float)
    return pd.to_numeric(ndx["Close"], errors="coerce").astype(float).dropna()


def compute_indicators(ndx: pd.DataFrame, cfg: Optional[PositionTradingConfig] = None) -> pd.DataFrame:
    """Causal indicators: every row uses only bars up to and including that row."""
    cfg = cfg or PositionTradingConfig()
    closes = _close_series(ndx)
    out = pd.DataFrame(index=closes.index)
    out["Close"] = closes
    out["SMA_REGIME"] = closes.rolling(cfg.ma_regime).mean()
    out["SMA_TREND"] = closes.rolling(cfg.ma_trend).mean()
    out["ROC"] = (closes / closes.shift(cfg.roc_period) - 1.0) * 100.0
    out["ROC_CHANGE"] = out["ROC"].diff(cfg.roc_accel_window)  # dV/dt: >0 = accel, <0 = decel
    if "High" in ndx.columns and "Low" in ndx.columns:
        high = pd.to_numeric(ndx["High"], errors="coerce").reindex(closes.index)
        low = pd.to_numeric(ndx["Low"], errors="coerce").reindex(closes.index)
        prev = closes.shift(1)
        true_range = pd.concat([high - low, (high - prev).abs(), (low - prev).abs()], axis=1).max(
            axis=1, skipna=False
        )
        out["ATR_PCT"] = true_range.rolling(cfg.atr_period).mean() / closes
    else:
        out["ATR_PCT"] = np.nan
    return out


def align_close_to_index(source: Any, index: pd.DatetimeIndex, max_age_days: int = 5) -> pd.Series:
    """Align a daily close series (e.g. VIX) to `index` by date.

    Uses the last value on or before each date; values older than `max_age_days`
    are NaN (unknown), never carried forward silently.
    """
    empty = pd.Series(np.nan, index=index, dtype=float)
    if source is None:
        return empty
    series = source["Close"] if isinstance(source, pd.DataFrame) and "Close" in source.columns else source
    if isinstance(source, pd.DataFrame) and "Close" not in source.columns:
        return empty
    series = pd.to_numeric(pd.Series(series), errors="coerce").dropna()
    if series.empty:
        return empty
    series.index = pd.to_datetime(series.index).normalize()
    series = series[~series.index.duplicated(keep="last")].sort_index()
    target = pd.DatetimeIndex(index).normalize()
    aligned = series.reindex(target, method="ffill", tolerance=pd.Timedelta(days=max_age_days))
    aligned.index = index
    return aligned.astype(float)


def latest_aligned_value(source: Any, date: Optional[pd.Timestamp], max_age_days: int = 5) -> Optional[float]:
    if date is None:
        return None
    aligned = align_close_to_index(source, pd.DatetimeIndex([date]), max_age_days)
    value = aligned.iloc[0]
    return float(value) if _finite(value) else None


def _momentum_label(roc: float, cfg: PositionTradingConfig) -> str:
    if roc > cfg.roc_strong_pct:
        return "STRONG"
    if roc >= 0:
        return "NEUTRAL"
    return "WEAK"


def _volatility_label(atr_pct: float, cfg: PositionTradingConfig) -> str:
    if atr_pct < cfg.atr_low:
        return "LOW"
    if atr_pct <= cfg.atr_high:
        return "MEDIUM"
    return "HIGH"


def _classify(
    close: float, sma_regime: float, sma_trend: float, roc: float, atr_pct: float, cfg: PositionTradingConfig
) -> tuple[str, float, float, str]:
    """Return (state, tqqq, sqqq, reason) before any overlay."""
    strong_trend = sma_trend > sma_regime
    if close > sma_regime:
        if strong_trend and roc > 0 and atr_pct < cfg.atr_high:
            return (
                STATE_STRONG_BULL, cfg.strong_bull_target, 0.0,
                "Above 200d SMA, 50d > 200d, 20d ROC > 0, ATR below high-volatility limit",
            )
        if roc >= 0:
            return (
                STATE_MODERATE_BULL, cfg.moderate_bull_target, 0.0,
                "Above 200d SMA with non-negative 20d ROC (trend or volatility not strong enough for 100%)",
            )
        return STATE_WEAK_BULL, cfg.weak_bull_target, 0.0, "Above 200d SMA but 20d ROC < 0"
    if atr_pct > cfg.atr_extreme:
        return (
            STATE_EXTREME_BEAR, 0.0, cfg.extreme_bear_target,
            "Below 200d SMA with ATR above the extreme-volatility limit",
        )
    if roc < 0 and sma_trend < sma_regime:
        return (
            STATE_STRONG_BEAR, 0.0, cfg.strong_bear_target,
            "Below 200d SMA, 20d ROC < 0, 50d < 200d (SQQQ capped to limit decay)",
        )
    if roc > 0:
        return STATE_BEAR_RECOVERY, 0.0, 0.0, "Below 200d SMA with positive ROC: stay in cash during bear rally"
    return STATE_BEAR_CASH, 0.0, 0.0, "Below 200d SMA without a confirmed bear trend: stay in cash"


def apply_overlays(
    tqqq: float,
    sqqq: float,
    cfg: PositionTradingConfig,
    vix: Optional[float] = None,
    breadth_pct: Optional[float] = None,
    drawdown_multiplier: Optional[float] = None,
    roc_pct: Optional[float] = None,
    roc_change: Optional[float] = None,
) -> tuple[float, float, list[dict[str, str]]]:
    """Apply breadth, VIX, drawdown, then ROC-accel overlay, in that order."""
    overlays: list[dict[str, str]] = []

    if not _finite(breadth_pct):
        overlays.append({"name": "breadth", "status": "unavailable", "detail": "No breadth input; filter skipped"})
    elif float(breadth_pct) < cfg.breadth_min_pct and tqqq > 0:
        tqqq *= cfg.breadth_multiplier
        overlays.append({
            "name": "breadth", "status": "applied",
            "detail": f"Breadth {float(breadth_pct):.1f}% < {cfg.breadth_min_pct:.0f}%: long x{cfg.breadth_multiplier}",
        })
    else:
        overlays.append({"name": "breadth", "status": "not_triggered", "detail": f"Breadth {float(breadth_pct):.1f}%"})

    if not _finite(vix):
        overlays.append({"name": "vix", "status": "unavailable", "detail": "No current VIX value; filter skipped"})
    elif float(vix) > cfg.vix_threshold and tqqq > 0:
        tqqq *= cfg.vix_multiplier
        overlays.append({
            "name": "vix", "status": "applied",
            "detail": f"VIX {float(vix):.1f} > {cfg.vix_threshold:.0f}: long x{cfg.vix_multiplier}",
        })
    else:
        overlays.append({"name": "vix", "status": "not_triggered", "detail": f"VIX {float(vix):.1f}"})

    if drawdown_multiplier is None:
        overlays.append({
            "name": "drawdown", "status": "not_applicable",
            "detail": "No strategy equity history; drawdown overlay is evaluated in backtests only",
        })
    elif float(drawdown_multiplier) < 1.0:
        tqqq *= float(drawdown_multiplier)
        sqqq *= float(drawdown_multiplier)
        overlays.append({
            "name": "drawdown", "status": "applied",
            "detail": f"Strategy drawdown protection: all positions x{float(drawdown_multiplier):.2f}",
        })
    else:
        overlays.append({"name": "drawdown", "status": "not_triggered", "detail": "No drawdown reduction active"})

    if not cfg.use_roc_accel:
        overlays.append({"name": "roc_accel", "status": "disabled", "detail": "ROC acceleration overlay off"})
    elif not _finite(roc_pct) or not _finite(roc_change):
        overlays.append({"name": "roc_accel", "status": "unavailable",
                         "detail": "ROC or ROC_CHANGE missing; accel overlay skipped"})
    elif float(roc_pct) <= cfg.roc_accel_min_roc:
        overlays.append({"name": "roc_accel", "status": "not_triggered",
                         "detail": (
                             f"ROC={float(roc_pct):.2f}% below min_roc threshold "
                             f"{cfg.roc_accel_min_roc:.1f}% — signal requires meaningful momentum"
                         )})
    elif float(roc_change) < -cfg.roc_accel_min_change and tqqq > 0:
        if cfg.roc_accel_trim < 1.0:
            tqqq *= cfg.roc_accel_trim
            overlays.append({"name": "roc_accel", "status": "applied",
                             "detail": (
                                 f"EXHAUSTION_WARNING: ROC={float(roc_pct):.2f}% positive but "
                                 f"decelerating {float(roc_change):+.2f}pp/{cfg.roc_accel_window}d "
                                 f"(threshold >{cfg.roc_accel_min_change:.1f}pp) "
                                 f"— TQQQ trimmed x{cfg.roc_accel_trim}"
                             )})
        else:
            overlays.append({"name": "roc_accel", "status": "not_triggered",
                             "detail": (
                                 f"EXHAUSTION_WARNING detected but trim=1.0 (no-op): "
                                 f"ROC={float(roc_pct):.2f}% decelerating {float(roc_change):+.2f}pp"
                             )})
    else:
        overlays.append({"name": "roc_accel", "status": "not_triggered",
                         "detail": (
                             f"CONFIRM_MOMENTUM: ROC={float(roc_pct):.2f}% / "
                             f"change={float(roc_change):+.2f}pp/{cfg.roc_accel_window}d "
                             f"(threshold {cfg.roc_accel_min_change:.1f}pp not exceeded)"
                         )})

    return _bounded(tqqq), _bounded(sqqq), overlays


def allocate_from_indicators(
    date: Optional[pd.Timestamp],
    close: float,
    sma_regime: float,
    sma_trend: float,
    roc_pct: float,
    atr_pct: float,
    cfg: Optional[PositionTradingConfig] = None,
    vix: Optional[float] = None,
    breadth_pct: Optional[float] = None,
    drawdown_multiplier: Optional[float] = None,
    roc_change: Optional[float] = None,
) -> PositionAllocation:
    cfg = cfg or PositionTradingConfig()
    indicators = {
        "close": float(close) if _finite(close) else None,
        "sma_regime": float(sma_regime) if _finite(sma_regime) else None,
        "sma_trend": float(sma_trend) if _finite(sma_trend) else None,
        "roc_pct": float(roc_pct) if _finite(roc_pct) else None,
        "roc_change": float(roc_change) if _finite(roc_change) else None,
        "atr_pct": float(atr_pct) if _finite(atr_pct) else None,
        "vix": float(vix) if _finite(vix) else None,
        "breadth_pct": float(breadth_pct) if _finite(breadth_pct) else None,
    }
    if not all(_finite(v) for v in (close, sma_regime, sma_trend, roc_pct, atr_pct)):
        return PositionAllocation(
            date, STATE_UNKNOWN, "UNKNOWN", "UNKNOWN", "UNKNOWN", "UNKNOWN",
            0.0, 0.0, 0.0, 0.0, 1.0, indicators, [],
            ["Insufficient or missing NDX history/indicator values: 100% cash"],
        )

    state, base_tqqq, base_sqqq, reason = _classify(close, sma_regime, sma_trend, roc_pct, atr_pct, cfg)
    tqqq, sqqq, overlays = apply_overlays(
        base_tqqq, base_sqqq, cfg, vix, breadth_pct, drawdown_multiplier,
        roc_pct=roc_pct, roc_change=roc_change,
    )
    cash = _bounded(1.0 - tqqq - sqqq)
    reasoning = [f"{state}: {reason}"] + [f"{o['name']} [{o['status']}]: {o['detail']}" for o in overlays]
    return PositionAllocation(
        date=date,
        state=state,
        regime="BULL" if close > sma_regime else "BEAR",
        trend="STRONG" if sma_trend > sma_regime else "WEAK",
        momentum=_momentum_label(roc_pct, cfg),
        volatility=_volatility_label(atr_pct, cfg),
        base_tqqq=base_tqqq,
        base_sqqq=base_sqqq,
        tqqq_target=tqqq,
        sqqq_target=sqqq,
        cash_target=cash,
        indicators=indicators,
        overlays=overlays,
        reasoning=reasoning,
    )


def evaluate_position(
    ndx: pd.DataFrame,
    cfg: Optional[PositionTradingConfig] = None,
    vix: Optional[float] = None,
    breadth_pct: Optional[float] = None,
    drawdown_multiplier: Optional[float] = None,
) -> PositionAllocation:
    """Allocation for the latest NDX close."""
    cfg = cfg or PositionTradingConfig()
    ind = compute_indicators(ndx, cfg)
    if ind.empty:
        return allocate_from_indicators(None, np.nan, np.nan, np.nan, np.nan, np.nan, cfg)
    last = ind.iloc[-1]
    roc_change = last["ROC_CHANGE"] if "ROC_CHANGE" in ind.columns else None
    return allocate_from_indicators(
        ind.index[-1], last["Close"], last["SMA_REGIME"], last["SMA_TREND"], last["ROC"], last["ATR_PCT"],
        cfg, vix, breadth_pct, drawdown_multiplier,
        roc_change=float(roc_change) if _finite(roc_change) else None,
    )


def update_drawdown_level(
    equity: float, peak: float, level: float, cfg: PositionTradingConfig
) -> tuple[float, float]:
    """Latching drawdown multiplier: reduces at -10%/-15%, restored only at a new equity high."""
    if equity > peak:
        return 1.0, equity
    drawdown = 1.0 - equity / peak if peak > 0 else 0.0
    if drawdown >= cfg.drawdown_level_2:
        level = min(level, cfg.drawdown_multiplier_2)
    elif drawdown >= cfg.drawdown_level_1:
        level = min(level, cfg.drawdown_multiplier_1)
    return level, peak


@dataclass
class ShareDelta:
    symbol: str
    target_shares: int
    current_shares: int
    delta_shares: int
    target_weight: float


def calculate_share_deltas(
    account_value: float,
    prices: dict[str, float],
    weights: dict[str, float],
    current_shares: dict[str, int],
) -> list[ShareDelta]:
    if account_value <= 0:
        raise ValueError("account_value must be positive")
    out: list[ShareDelta] = []
    for symbol in ("TQQQ", "SQQQ"):
        weight = _bounded(weights.get(symbol, 0.0))
        price = float(prices.get(symbol, 0.0))
        target = int(math.floor((account_value * weight) / price)) if price > 0 else 0
        current = int(current_shares.get(symbol, 0))
        out.append(ShareDelta(symbol, target, current, target - current, weight))
    return out


@dataclass
class BacktestResult:
    parameter_hash: str
    start_date: str
    end_date: str
    initial_capital: float
    final_equity: float
    cagr: float
    volatility: float
    sharpe: float
    max_drawdown: float
    max_drawdown_duration: int
    num_rebalances: int
    trades_per_week: float
    turnover: float
    benchmark_cagr: float
    benchmark_max_drawdown: float
    tqqq_buy_hold_max_drawdown: float
    real_etf_mode: bool = False
    real_etf_days: int = 0
    proxy_fallback_days: int = 0
    annual_returns: dict[int, float] = field(default_factory=dict)
    state_days: dict[str, int] = field(default_factory=dict)
    overlay_days: dict[str, int] = field(default_factory=dict)
    equity_curve: pd.DataFrame = field(default_factory=pd.DataFrame)
    assumptions: list[str] = field(default_factory=list)


def _annualized_cagr(equity: pd.Series) -> float:
    equity = equity.dropna()
    if len(equity) < 2:
        return 0.0
    years = max((equity.index[-1] - equity.index[0]).days / 365.25, 1.0 / 252.0)
    start, end = float(equity.iloc[0]), float(equity.iloc[-1])
    if start <= 0 or end <= 0:
        return 0.0
    return (end / start) ** (1.0 / years) - 1.0


def _max_drawdown(equity: pd.Series) -> tuple[float, int]:
    if equity.empty:
        return 0.0, 0
    drawdown = equity / equity.cummax() - 1.0
    running = longest = 0
    for value in drawdown:
        running = running + 1 if value < 0 else 0
        longest = max(longest, running)
    return float(drawdown.min()), longest


def _actual_returns(etf: Optional[pd.DataFrame], index: pd.DatetimeIndex) -> Optional[pd.Series]:
    if etf is None or etf.empty or "Close" not in etf.columns:
        return None
    closes = pd.to_numeric(etf["Close"], errors="coerce").dropna()
    closes.index = pd.to_datetime(closes.index).normalize()
    closes = closes[~closes.index.duplicated(keep="last")].sort_index()
    returns = closes.pct_change()
    return returns.reindex(pd.DatetimeIndex(index).normalize()).set_axis(index)


def compare_proxy_to_real(ndx: pd.DataFrame, etf: pd.DataFrame, leverage: float) -> dict[str, Any]:
    """How far a `leverage` x NDX daily-return proxy is from the real ETF over their common days."""
    closes = _close_series(ndx)
    ndx_returns = closes.pct_change()
    real = _actual_returns(etf, closes.index)
    if real is None:
        raise ValueError("ETF data has no Close column")
    both = real.notna() & ndx_returns.notna()
    if int(both.sum()) < 2:
        raise ValueError("No overlapping days between NDX and the ETF")
    actual = real[both]
    proxy = leverage * ndx_returns[both]
    real_curve = (1.0 + actual).cumprod()
    proxy_curve = (1.0 + proxy).cumprod()
    return {
        "leverage": leverage,
        "common_days": int(both.sum()),
        "start": str(actual.index[0].date()),
        "end": str(actual.index[-1].date()),
        "daily_return_correlation": float(actual.corr(proxy)),
        "mean_abs_daily_error": float((actual - proxy).abs().mean()),
        "real_total_return": float(real_curve.iloc[-1] - 1.0),
        "proxy_total_return": float(proxy_curve.iloc[-1] - 1.0),
        "real_max_drawdown": _max_drawdown(real_curve)[0],
        "proxy_max_drawdown": _max_drawdown(proxy_curve)[0],
    }


def run_position_backtest(
    ndx: pd.DataFrame,
    tqqq: Optional[pd.DataFrame] = None,
    sqqq: Optional[pd.DataFrame] = None,
    cfg: Optional[PositionTradingConfig] = None,
    vix: Optional[pd.DataFrame] = None,
    breadth: Optional[pd.Series] = None,
    initial_capital: float = 100_000.0,
    commission_pct: float = 0.001,
    slippage_pct: float = 0.0005,
    execution_delay_bars: int = 1,
    require_real_etfs: bool = False,
    start_date: Optional[str] = None,
) -> BacktestResult:
    """Close-signal backtest with no lookahead.

    A target decided from data through close k is held starting `execution_delay_bars`
    closes later (default 1 = executed at the next close), and earns the return
    from that close to the following one.  Drawdown protection uses this
    strategy's own equity.  Missing VIX/breadth days leave that overlay off.

    With `require_real_etfs=True` both TQQQ and SQQQ histories must be supplied and the
    test window starts where both have data, so returns come from the real ETFs;
    any position-day that still lacks an ETF return falls back to the +/-3x proxy and
    is counted in `proxy_fallback_days`.
    """
    cfg = cfg or PositionTradingConfig()
    if execution_delay_bars < 0:
        raise ValueError("execution_delay_bars must be >= 0")
    ind = compute_indicators(ndx, cfg)
    index = ind.index
    valid = ind[["Close", "SMA_REGIME", "SMA_TREND", "ROC", "ATR_PCT"]].notna().all(axis=1).to_numpy()
    if not valid.any():
        raise ValueError(f"NDX history needs more than {cfg.ma_regime} valid bars with High/Low/Close data")
    start = int(np.argmax(valid))
    n = len(ind)
    if start_date:
        start = max(start, int(index.searchsorted(pd.Timestamp(start_date))))
    if n - start < execution_delay_bars + 3:
        raise ValueError("Not enough NDX history after indicator warm-up")

    close = ind["Close"].to_numpy(dtype=float)
    sma_regime = ind["SMA_REGIME"].to_numpy(dtype=float)
    sma_trend = ind["SMA_TREND"].to_numpy(dtype=float)
    roc = ind["ROC"].to_numpy(dtype=float)
    roc_change_arr = ind["ROC_CHANGE"].to_numpy(dtype=float) if "ROC_CHANGE" in ind.columns else np.full(len(ind), np.nan)
    atr_pct = ind["ATR_PCT"].to_numpy(dtype=float)
    vix_values = align_close_to_index(vix, index).to_numpy(dtype=float)
    breadth_values = align_close_to_index(breadth, index).to_numpy(dtype=float)

    ndx_returns = pd.Series(close, index=index).pct_change().to_numpy(dtype=float)
    tqqq_actual = _actual_returns(tqqq, index)
    sqqq_actual = _actual_returns(sqqq, index)
    tqqq_real = np.isfinite(tqqq_actual.to_numpy(dtype=float)) if tqqq_actual is not None else np.zeros(n, dtype=bool)
    sqqq_real = np.isfinite(sqqq_actual.to_numpy(dtype=float)) if sqqq_actual is not None else np.zeros(n, dtype=bool)
    if require_real_etfs:
        if tqqq_actual is None or sqqq_actual is None:
            raise ValueError("require_real_etfs needs both TQQQ and SQQQ price history")
        both_real = tqqq_real & sqqq_real
        if not both_real.any():
            raise ValueError("TQQQ/SQQQ history has no days overlapping the NDX history")
        start = max(start, int(np.argmax(both_real)) - 1)
        if n - start < execution_delay_bars + 3:
            raise ValueError("Not enough overlapping NDX/TQQQ/SQQQ history for a real-ETF backtest")
    tqqq_proxy = 3.0 * ndx_returns
    sqqq_proxy = -3.0 * ndx_returns
    tqqq_returns = np.where(tqqq_real, tqqq_actual.to_numpy(dtype=float), tqqq_proxy) if tqqq_actual is not None else tqqq_proxy
    sqqq_returns = np.where(sqqq_real, sqqq_actual.to_numpy(dtype=float), sqqq_proxy) if sqqq_actual is not None else sqqq_proxy
    real_etf_days = 0
    proxy_fallback_days = 0

    equity = float(initial_capital)
    peak = equity
    level = 1.0
    prev_weights = (0.0, 0.0)
    decided: dict[int, tuple[float, float]] = {}
    turnover = 0.0
    rebalances = 0
    state_days: dict[str, int] = {}
    overlay_days = {"breadth_applied": 0, "vix_applied": 0, "drawdown_applied": 0,
                    "breadth_available": 0, "vix_available": 0,
                    "roc_accel_applied": 0, "roc_accel_available": 0}
    dates = [index[start]]
    equities = [equity]
    weight_rows = [(0.0, 0.0, 1.0)]

    for k in range(start, n - 1):
        level, peak = update_drawdown_level(equity, peak, level, cfg)
        alloc = allocate_from_indicators(
            index[k], close[k], sma_regime[k], sma_trend[k], roc[k], atr_pct[k], cfg,
            vix=vix_values[k] if np.isfinite(vix_values[k]) else None,
            breadth_pct=breadth_values[k] if np.isfinite(breadth_values[k]) else None,
            drawdown_multiplier=level,
            roc_change=float(roc_change_arr[k]) if np.isfinite(roc_change_arr[k]) else None,
        )
        decided[k] = (alloc.tqqq_target, alloc.sqqq_target)
        state_days[alloc.state] = state_days.get(alloc.state, 0) + 1
        for overlay in alloc.overlays:
            if overlay["status"] == "applied":
                key = f"{overlay['name']}_applied"
                if key in overlay_days:
                    overlay_days[key] += 1
            if overlay["name"] in ("breadth", "vix") and overlay["status"] != "unavailable":
                overlay_days[f"{overlay['name']}_available"] += 1
            if overlay["name"] == "roc_accel" and overlay["status"] not in ("disabled", "unavailable"):
                overlay_days["roc_accel_available"] += 1

        held = decided.get(k - execution_delay_bars, (0.0, 0.0))
        for weight, is_real in ((held[0], tqqq_real[k + 1]), (held[1], sqqq_real[k + 1])):
            if weight > 0:
                if is_real:
                    real_etf_days += 1
                else:
                    proxy_fallback_days += 1
        change = abs(held[0] - prev_weights[0]) + abs(held[1] - prev_weights[1])
        cost = change * (commission_pct + slippage_pct)
        gross = held[0] * tqqq_returns[k + 1] + held[1] * sqqq_returns[k + 1]
        equity *= max(0.0, 1.0 + gross - cost)
        turnover += change
        if change > 1e-9:
            rebalances += 1
        prev_weights = held
        dates.append(index[k + 1])
        equities.append(equity)
        weight_rows.append((held[0], held[1], _bounded(1.0 - held[0] - held[1])))

    curve = pd.DataFrame(
        {"Equity": equities,
         "TQQQ": [w[0] for w in weight_rows], "SQQQ": [w[1] for w in weight_rows],
         "CASH": [w[2] for w in weight_rows]},
        index=pd.DatetimeIndex(dates),
    )
    equity_series = curve["Equity"]
    first = index[start]
    benchmark = pd.Series(close, index=index).reindex(curve.index) / close[start] * initial_capital
    curve["NDX"] = benchmark.to_numpy()
    tqqq_hold = pd.Series(
        np.cumprod(1.0 + np.nan_to_num(tqqq_returns[start + 1:], nan=0.0)) * initial_capital,
        index=index[start + 1:],
    )
    tqqq_hold.loc[first] = initial_capital
    tqqq_hold = tqqq_hold.sort_index()

    returns = equity_series.pct_change().dropna()
    volatility = float(returns.std(ddof=1) * math.sqrt(252)) if len(returns) > 1 else 0.0
    sharpe = float(returns.mean() * 252 / volatility) if volatility > 0 else 0.0
    max_dd, max_dd_duration = _max_drawdown(equity_series)
    benchmark_dd, _ = _max_drawdown(benchmark)
    tqqq_dd, _ = _max_drawdown(tqqq_hold)
    years = max((curve.index[-1] - curve.index[0]).days / 365.25, 1.0 / 52.0)

    by_year = equity_series.groupby(equity_series.index.year).last()
    previous = pd.concat([pd.Series([initial_capital]), by_year.iloc[:-1]]).to_numpy()
    annual_returns = {int(y): float(v / p - 1.0) for y, v, p in zip(by_year.index, by_year.to_numpy(), previous)}

    delay_text = "next close" if execution_delay_bars == 1 else f"{execution_delay_bars} closes later"
    assumptions = [
        f"Signal from close k is executed {delay_text} (execution_delay_bars={execution_delay_bars}); "
        "it earns the following close-to-close return.",
        "Cost = (commission + slippage) x traded ETF weight; cash leg is not charged.",
        "No short-borrow, tax, margin-interest, or bid/ask modelling; Sharpe uses 0% risk-free rate.",
        "Drawdown overlay uses this strategy's own simulated equity (-10% x0.75, -15% x0.50, restored at a new high).",
    ]
    if breadth is None:
        assumptions.append("Breadth filter not applied in backtest: no historical breadth series available.")
    if overlay_days["vix_available"] == 0:
        assumptions.append("VIX filter not applied in backtest: no VIX history supplied.")
    elif overlay_days["vix_available"] < len(decided):
        assumptions.append("VIX filter skipped on days without a recent VIX value (before ~1990 or data gaps).")
    if tqqq_actual is None:
        assumptions.append("TQQQ is a +3x NDX daily-return proxy; the real ETF path is not reconstructed.")
    if sqqq_actual is None:
        assumptions.append("SQQQ is a -3x NDX daily-return proxy; the real ETF path is not reconstructed.")
    if require_real_etfs:
        assumptions.append(
            f"Real-ETF mode: window starts at the first date both ETFs have data; "
            f"{real_etf_days} position-days used real ETF returns, {proxy_fallback_days} fell back to the proxy."
        )
    elif tqqq_actual is not None or sqqq_actual is not None:
        assumptions.append(
            f"ETF history supplied: {real_etf_days} position-days used real ETF returns, "
            f"{proxy_fallback_days} used the +/-3x proxy (dates before the ETFs existed or gaps)."
        )

    return BacktestResult(
        parameter_hash=cfg.parameter_hash(),
        start_date=str(curve.index[0].date()),
        end_date=str(curve.index[-1].date()),
        initial_capital=float(initial_capital),
        final_equity=float(equity_series.iloc[-1]),
        cagr=_annualized_cagr(equity_series),
        volatility=volatility,
        sharpe=sharpe,
        max_drawdown=max_dd,
        max_drawdown_duration=max_dd_duration,
        num_rebalances=rebalances,
        trades_per_week=rebalances / (years * 52.0),
        turnover=turnover,
        benchmark_cagr=_annualized_cagr(benchmark),
        benchmark_max_drawdown=benchmark_dd,
        tqqq_buy_hold_max_drawdown=tqqq_dd,
        real_etf_mode=require_real_etfs,
        real_etf_days=real_etf_days,
        proxy_fallback_days=proxy_fallback_days,
        annual_returns=annual_returns,
        state_days=state_days,
        overlay_days=overlay_days,
        equity_curve=curve,
        assumptions=assumptions,
    )
