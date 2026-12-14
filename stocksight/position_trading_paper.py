"""
Persistent paper account for the NDX / TQQQ / SQQQ rules.

A local JSON ledger (cash, shares, NAV history, latched drawdown level).  No broker is
contacted.  Each step marks the account to the latest close, applies the strategy's own
drawdown protection from the account's NAV, rebalances at that close and charges costs.
Fills at the decision close assume a near-close execution (the 10-minute protocol); the
backtest default is the more conservative next-close fill.
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import Any, Optional

import pandas as pd

from position_trading_strategy import (
    PositionAllocation,
    PositionTradingConfig,
    evaluate_position,
    update_drawdown_level,
)

LEDGER_VERSION = 1
SYMBOLS = ("TQQQ", "SQQQ")


class PaperAccountError(ValueError):
    """The step cannot be applied safely (stale/missing data, duplicate or earlier date)."""


def default_account_path() -> Path:
    return Path("output") / "position_trading_paper" / "account.json"


def new_account(initial_cash: float = 100_000.0) -> dict[str, Any]:
    if not math.isfinite(initial_cash) or initial_cash <= 0:
        raise PaperAccountError("initial_cash must be positive")
    return {
        "version": LEDGER_VERSION,
        "initial_cash": float(initial_cash),
        "cash": float(initial_cash),
        "shares": {s: 0 for s in SYMBOLS},
        "peak_nav": float(initial_cash),
        "drawdown_level": 1.0,
        "last_date": None,
        "history": [],
    }


def load_account(path: Path) -> Optional[dict[str, Any]]:
    path = Path(path)
    if not path.exists():
        return None
    account = json.loads(path.read_text(encoding="utf-8"))
    if account.get("version") != LEDGER_VERSION:
        raise PaperAccountError(f"Unsupported ledger version {account.get('version')!r} in {path}")
    return account


def save_account(account: dict[str, Any], path: Path) -> None:
    """Atomic write so an interrupted run cannot leave a half-written ledger."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(account, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def account_nav(account: dict[str, Any], prices: dict[str, float]) -> float:
    return float(account["cash"]) + sum(int(account["shares"][s]) * float(prices[s]) for s in SYMBOLS)


def _validate_prices(prices: dict[str, float]) -> None:
    for symbol in SYMBOLS:
        value = prices.get(symbol)
        if value is None or not math.isfinite(float(value)) or float(value) <= 0:
            raise PaperAccountError(f"Missing or invalid {symbol} close: refusing to trade on unknown price")


def prices_on_date(date: Any, frames: dict[str, pd.DataFrame]) -> dict[str, float]:
    """Close of each ETF on exactly `date`; a missing bar is an error, never a stale price."""
    day = pd.Timestamp(date).normalize()
    out: dict[str, float] = {}
    for symbol in SYMBOLS:
        frame = frames.get(symbol)
        closes = pd.to_numeric(frame["Close"], errors="coerce").dropna() if frame is not None and "Close" in frame else None
        if closes is None or day not in closes.index:
            raise PaperAccountError(f"No {symbol} close for {day.date()}: data is stale or incomplete")
        out[symbol] = float(closes.loc[day])
    return out


def step_account(
    account: dict[str, Any],
    ndx: pd.DataFrame,
    prices: dict[str, float],
    cfg: Optional[PositionTradingConfig] = None,
    vix: Optional[float] = None,
    breadth_pct: Optional[float] = None,
    commission_pct: float = 0.001,
    slippage_pct: float = 0.0005,
) -> tuple[dict[str, Any], PositionAllocation, bool]:
    """Advance the account to the latest NDX close.

    Returns (account, allocation, applied).  `applied` is False when that date was
    already stepped (the call is then a no-op).  Raises PaperAccountError for a date
    earlier than the last step, or when ETF prices are not for the allocation date.
    """
    cfg = cfg or PositionTradingConfig()
    _validate_prices(prices)
    probe = evaluate_position(ndx, cfg, vix=vix, breadth_pct=breadth_pct)
    if probe.date is None:
        raise PaperAccountError("No NDX history available")
    date = str(pd.Timestamp(probe.date).date())
    last = account.get("last_date")
    if last is not None and date == last:
        return account, probe, False
    if last is not None and date < last:
        raise PaperAccountError(f"NDX data ends {date}, before the account's last step {last}")

    nav = account_nav(account, prices)
    level, peak = update_drawdown_level(nav, float(account["peak_nav"]), float(account["drawdown_level"]), cfg)
    allocation = evaluate_position(ndx, cfg, vix=vix, breadth_pct=breadth_pct, drawdown_multiplier=level)

    cost_rate = commission_pct + slippage_pct
    investable = nav * (1.0 - cost_rate)
    targets = {
        "TQQQ": int(math.floor(investable * allocation.tqqq_target / float(prices["TQQQ"]))),
        "SQQQ": int(math.floor(investable * allocation.sqqq_target / float(prices["SQQQ"]))),
    }
    cash = float(account["cash"])
    shares = {s: int(account["shares"][s]) for s in SYMBOLS}
    traded = 0.0
    trades = []
    for symbol in sorted(SYMBOLS, key=lambda s: targets[s] - shares[s]):  # sells first
        delta = targets[symbol] - shares[symbol]
        if delta == 0:
            continue
        notional = abs(delta) * float(prices[symbol])
        fee = notional * cost_rate
        cash += -delta * float(prices[symbol]) - fee
        shares[symbol] = targets[symbol]
        traded += notional
        trades.append({"symbol": symbol, "delta_shares": int(delta), "price": float(prices[symbol]), "cost": fee})
    if cash < -1e-6:
        raise PaperAccountError("Rebalance would need negative cash; ledger left unchanged")

    new_nav = cash + sum(shares[s] * float(prices[s]) for s in SYMBOLS)
    peak = max(peak, new_nav)
    updated = dict(account)
    updated.update({
        "cash": float(cash),
        "shares": shares,
        "peak_nav": float(peak),
        "drawdown_level": float(level),
        "last_date": date,
        "history": list(account["history"]) + [{
            "date": date,
            "nav": float(new_nav),
            "cash": float(cash),
            "shares": dict(shares),
            "prices": {s: float(prices[s]) for s in SYMBOLS},
            "state": allocation.state,
            "target_weights": {"TQQQ": allocation.tqqq_target, "SQQQ": allocation.sqqq_target,
                               "CASH": allocation.cash_target},
            "drawdown_level": float(level),
            "turnover": float(traded),
            "trades": trades,
        }],
    })
    return updated, allocation, True


def account_summary(account: dict[str, Any]) -> dict[str, Any]:
    history = account.get("history") or []
    nav = history[-1]["nav"] if history else float(account["cash"])
    peak = float(account["peak_nav"])
    return {
        "initial_cash": account["initial_cash"],
        "last_date": account.get("last_date"),
        "nav": float(nav),
        "total_return": float(nav / account["initial_cash"] - 1.0),
        "cash": account["cash"],
        "shares": account["shares"],
        "peak_nav": peak,
        "current_drawdown": float(nav / peak - 1.0) if peak > 0 else 0.0,
        "drawdown_level": account["drawdown_level"],
        "steps": len(history),
    }
