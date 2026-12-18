"""<Strategy name> (spec: docs/strategies/<slug>/SPEC.md).

Template following the conventions of position_trading_strategy.py:
frozen config + parameter hash, trailing-only indicators, pure evaluate(),
close-signal backtest with execution delay and per-side costs.
Copy to stocksight/<slug>_strategy.py and replace the TODOs.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass, field
from typing import Any, Optional

import numpy as np
import pandas as pd

TRADING_DAYS = 252


@dataclass(frozen=True)
class StrategyConfig:
    """Every parameter lives here. Changing any value is a new revision (new hash)."""

    fast_window: int = 20  # TODO: replace with the spec's parameters
    slow_window: int = 100
    exposure: float = 1.0

    def parameter_hash(self) -> str:
        payload = json.dumps(asdict(self), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


@dataclass
class Signal:
    date: Optional[pd.Timestamp]
    target: float  # fraction of capital, 0 = flat
    reasoning: list[str] = field(default_factory=list)


@dataclass
class BacktestResult:
    parameter_hash: str
    start_date: str
    end_date: str
    cagr: float
    volatility: float
    sharpe: float
    max_drawdown: float
    num_trades: int
    benchmark_cagr: float
    benchmark_max_drawdown: float
    equity_curve: pd.DataFrame = field(default_factory=pd.DataFrame)  # columns: Equity, Benchmark, Target


def compute_indicators(df: pd.DataFrame, cfg: StrategyConfig) -> pd.DataFrame:
    """Trailing windows only. Never shift(-n), center=True, or whole-sample normalisation."""
    close = df["Close"].astype(float)
    out = pd.DataFrame(index=df.index)
    out["Close"] = close
    out["FAST"] = close.rolling(cfg.fast_window, min_periods=cfg.fast_window).mean()  # TODO
    out["SLOW"] = close.rolling(cfg.slow_window, min_periods=cfg.slow_window).mean()  # TODO
    return out


def _target_from_row(row: pd.Series, cfg: StrategyConfig) -> tuple[float, str]:
    if row[["FAST", "SLOW"]].isna().any():
        return 0.0, "Insufficient history: flat"
    if row["FAST"] > row["SLOW"]:  # TODO: real rules from the spec
        return cfg.exposure, "fast > slow"
    return 0.0, "fast <= slow"


def evaluate(df: pd.DataFrame, cfg: Optional[StrategyConfig] = None) -> Signal:
    cfg = cfg or StrategyConfig()
    ind = compute_indicators(df, cfg)
    if ind.empty:
        return Signal(None, 0.0, ["No data: flat"])
    target, why = _target_from_row(ind.iloc[-1], cfg)
    return Signal(ind.index[-1], target, [why])


def _max_drawdown(equity: pd.Series) -> float:
    return float((equity / equity.cummax() - 1.0).min())


def _cagr(equity: pd.Series) -> float:
    years = len(equity) / TRADING_DAYS
    return float((equity.iloc[-1] / equity.iloc[0]) ** (1 / years) - 1) if years > 0 else 0.0


def run_backtest(
    df: pd.DataFrame,
    cfg: Optional[StrategyConfig] = None,
    initial_capital: float = 100_000.0,
    commission_pct: float = 0.001,
    slippage_pct: float = 0.0005,
    execution_delay_bars: int = 1,
) -> BacktestResult:
    """Target decided on close k is held from close k+delay and earns the next close-to-close return."""
    cfg = cfg or StrategyConfig()
    ind = compute_indicators(df, cfg)
    decided = pd.Series([_target_from_row(r, cfg)[0] for _, r in ind.iterrows()], index=ind.index)
    held = decided.shift(execution_delay_bars).fillna(0.0)
    ret = ind["Close"].pct_change().fillna(0.0)
    # Return of day t is earned by the position held at close t-1.
    traded = held.diff().abs().fillna(held.abs())
    strat_ret = held.shift(1).fillna(0.0) * ret - traded * (commission_pct + slippage_pct)

    warm = ind[["FAST", "SLOW"]].dropna().index  # TODO: list every indicator column
    first = ind.index.get_loc(warm[0]) if len(warm) else 0
    strat_ret, ret, held = strat_ret.iloc[first:], ret.iloc[first:], held.iloc[first:]
    equity = initial_capital * (1 + strat_ret).cumprod()
    bench = initial_capital * (1 + ret).cumprod()
    vol = float(strat_ret.std(ddof=1) * math.sqrt(TRADING_DAYS))
    sharpe = float(strat_ret.mean() / strat_ret.std(ddof=1) * math.sqrt(TRADING_DAYS)) if strat_ret.std(ddof=1) > 0 else 0.0
    return BacktestResult(
        parameter_hash=cfg.parameter_hash(),
        start_date=str(equity.index[0].date()),
        end_date=str(equity.index[-1].date()),
        cagr=_cagr(equity),
        volatility=vol,
        sharpe=sharpe,
        max_drawdown=_max_drawdown(equity),
        num_trades=int((held.diff().abs() > 1e-9).sum()),
        benchmark_cagr=_cagr(bench),
        benchmark_max_drawdown=_max_drawdown(bench),
        # "NDX" column name lets position_trading_analytics.build_analytics() use it as the benchmark.
        equity_curve=pd.DataFrame({"Equity": equity, "NDX": bench, "Target": held}),
    )
