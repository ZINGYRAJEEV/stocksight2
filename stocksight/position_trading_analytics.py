"""
Research diagnostics for position-trading equity curves.

Drawdown episodes, rolling-window stability, an earlier/later period split and a
strategy-decay check.  Everything here is descriptive: the v2.0 rules have fixed
parameters and nothing is fitted, so "later period" means the later part of the
history, not a held-out fit.  Pure functions over pandas Series; no network.
"""

from __future__ import annotations

import math
from typing import Any, Optional

import numpy as np
import pandas as pd

RECOVERY_RTOL = 1e-12
TRADING_DAYS = 252


def _clean(series: Any) -> Optional[pd.Series]:
    """Finite, positive, datetime-indexed series, or None (unknown, never a silent zero)."""
    if series is None:
        return None
    s = pd.Series(series)
    if s.empty or not isinstance(s.index, pd.DatetimeIndex):
        return None
    values = pd.to_numeric(s, errors="coerce").astype(float)
    arr = values.to_numpy()
    if not np.isfinite(arr).all() or (arr <= 0).any():
        return None
    return values.sort_index()


def _iso(ts: Any) -> str:
    return str(pd.Timestamp(ts).date())


def period_metrics(equity: Any) -> dict[str, Any]:
    s = _clean(equity)
    if s is None or len(s) < 2:
        return {"available": False}
    returns = s.pct_change().dropna()
    years = max((s.index[-1] - s.index[0]).days / 365.25, 1.0 / TRADING_DAYS)
    volatility = float(returns.std(ddof=1) * math.sqrt(TRADING_DAYS)) if len(returns) > 1 else 0.0
    sharpe = float(returns.mean() * TRADING_DAYS / volatility) if volatility > 0 else 0.0
    return {
        "available": True,
        "start": _iso(s.index[0]),
        "end": _iso(s.index[-1]),
        "days": int(len(s)),
        "total_return": float(s.iloc[-1] / s.iloc[0] - 1.0),
        "cagr": float((s.iloc[-1] / s.iloc[0]) ** (1.0 / years) - 1.0),
        "volatility": volatility,
        "sharpe": sharpe,
        "max_drawdown": float((s / s.cummax() - 1.0).min()),
    }


def drawdown_episodes(equity: Any, top_n: int = 5) -> dict[str, Any]:
    """The `top_n` deepest drawdowns (peak, trough, recovery, depth, duration in bars).

    A drawdown still open at the end is always reported in `open_episode`, even when
    it is not among the deepest.  Values within `RECOVERY_RTOL` of the running peak
    count as being at the peak.  Durations count observed bars, not calendar days.
    """
    s = _clean(equity)
    if s is None or len(s) < 2:
        return {"available": False, "reason": "equity must be finite, positive and datetime-indexed",
                "episodes": [], "open_episode": None}
    values = s.to_numpy()
    index = s.index
    last = len(values) - 1

    def episode(peak_i: int, trough_i: int, recovery_i: Optional[int]) -> dict[str, Any]:
        end_i = recovery_i if recovery_i is not None else last
        return {
            "peak_date": _iso(index[peak_i]),
            "trough_date": _iso(index[trough_i]),
            "recovery_date": _iso(index[recovery_i]) if recovery_i is not None else None,
            "depth": float(values[trough_i] / values[peak_i] - 1.0),
            "bars_peak_to_trough": int(trough_i - peak_i),
            "bars_peak_to_recovery": int(end_i - peak_i),
            "recovered": recovery_i is not None,
        }

    completed: list[dict[str, Any]] = []
    peak_i = 0
    trough_i: Optional[int] = None
    for i in range(1, len(values)):
        peak_value = values[peak_i]
        if values[i] >= peak_value * (1.0 - RECOVERY_RTOL):
            if trough_i is not None:
                completed.append(episode(peak_i, trough_i, i))
                trough_i = None
            if values[i] > peak_value:
                peak_i = i
        elif trough_i is None or values[i] < values[trough_i]:
            trough_i = i
    open_episode = episode(peak_i, trough_i, None) if trough_i is not None else None

    ranked = sorted(completed + ([open_episode] if open_episode else []), key=lambda e: e["depth"])
    return {"available": True, "episodes": ranked[: max(0, int(top_n))], "open_episode": open_episode}


def rolling_window_stats(
    equity: Any, benchmark: Any, window_months: int = 36, step_months: int = 12
) -> dict[str, Any]:
    """Stability across overlapping calendar windows, compared with a benchmark."""
    s, b = _clean(equity), _clean(benchmark)
    if s is None or b is None or window_months < 1 or step_months < 1:
        return {"available": False, "windows": [], "summary": {}}
    b = b.reindex(s.index, method="ffill").dropna()
    windows: list[dict[str, Any]] = []
    cursor = s.index[0]
    while True:
        window_end = cursor + pd.DateOffset(months=window_months)
        if window_end > s.index[-1]:
            break
        mine = period_metrics(s.loc[cursor:window_end])
        theirs = period_metrics(b.loc[cursor:window_end])
        if mine["available"] and theirs["available"]:
            windows.append({
                "start": mine["start"], "end": mine["end"],
                "total_return": mine["total_return"], "cagr": mine["cagr"],
                "sharpe": mine["sharpe"], "max_drawdown": mine["max_drawdown"],
                "benchmark_total_return": theirs["total_return"],
                "benchmark_max_drawdown": theirs["max_drawdown"],
                "beat_benchmark": bool(mine["total_return"] > theirs["total_return"]),
            })
        cursor = cursor + pd.DateOffset(months=step_months)
    if not windows:
        return {"available": False, "windows": [], "summary": {}}
    cagrs = [w["cagr"] for w in windows]
    return {
        "available": True,
        "window_months": window_months,
        "step_months": step_months,
        "windows": windows,
        "summary": {
            "windows": len(windows),
            "pct_positive": float(np.mean([w["total_return"] > 0 for w in windows])),
            "pct_beating_benchmark": float(np.mean([w["beat_benchmark"] for w in windows])),
            "median_cagr": float(np.median(cagrs)),
            "worst_cagr": float(min(cagrs)),
            "worst_max_drawdown": float(min(w["max_drawdown"] for w in windows)),
        },
    }


def period_split(equity: Any, benchmark: Any, fraction: float = 0.7) -> dict[str, Any]:
    """Earlier vs later part of the history (descriptive; no parameter was fitted to either)."""
    s, b = _clean(equity), _clean(benchmark)
    if s is None or b is None or not 0.1 <= fraction <= 0.9 or len(s) < 20:
        return {"available": False}
    cut = int(len(s) * fraction)
    b = b.reindex(s.index, method="ffill")
    return {
        "available": True,
        "fraction": fraction,
        "earlier": {"strategy": period_metrics(s.iloc[:cut]), "benchmark": period_metrics(b.iloc[:cut])},
        "later": {"strategy": period_metrics(s.iloc[cut - 1:]), "benchmark": period_metrics(b.iloc[cut - 1:])},
    }


def strategy_decay(
    equity: Any, recent_days: int = TRADING_DAYS, min_baseline_days: int = 2 * TRADING_DAYS, sharpe_drop: float = 0.5
) -> dict[str, Any]:
    """Recent Sharpe against the strategy's own earlier baseline.

    `status` is "flagged" when the recent Sharpe is more than `sharpe_drop` below the
    baseline.  The thresholds are assumed defaults, not tuned values.
    """
    s = _clean(equity)
    if s is None:
        return {"available": False, "status": "invalid_equity"}
    returns = s.pct_change().dropna()
    if len(returns) < recent_days + min_baseline_days:
        return {"available": False, "status": "insufficient_data",
                "needed_returns": recent_days + min_baseline_days, "have_returns": int(len(returns))}

    def sharpe(r: pd.Series) -> float:
        sd = float(r.std(ddof=1))
        return float(r.mean() / sd * math.sqrt(TRADING_DAYS)) if sd > 0 else 0.0

    recent, baseline = returns.iloc[-recent_days:], returns.iloc[:-recent_days]
    recent_sharpe, baseline_sharpe = sharpe(recent), sharpe(baseline)
    return {
        "available": True,
        "status": "flagged" if recent_sharpe < baseline_sharpe - sharpe_drop else "ok",
        "recent_sharpe": recent_sharpe,
        "baseline_sharpe": baseline_sharpe,
        "recent_days": recent_days,
        "baseline_days": int(len(baseline)),
        "sharpe_drop_threshold": sharpe_drop,
    }


def build_analytics(curve: pd.DataFrame) -> dict[str, Any]:
    """All diagnostics for a backtest curve with `Equity` and `NDX` columns."""
    if curve is None or curve.empty or "Equity" not in curve.columns:
        return {"available": False}
    benchmark = curve["NDX"] if "NDX" in curve.columns else None
    return {
        "available": True,
        "drawdowns": drawdown_episodes(curve["Equity"]),
        "rolling_windows": rolling_window_stats(curve["Equity"], benchmark),
        "period_split": period_split(curve["Equity"], benchmark),
        "decay": strategy_decay(curve["Equity"]),
    }
