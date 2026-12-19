"""Bridge: Markov Regime Screener results → eToro market orders.

Only LONG ideas the screener itself marks Eligible (signal ≥ +0.20 and no risk flags)
are offered by default; Caution rows can be opted in. Each order uses the screener's
ATR stop as the eToro stop-loss and, optionally, its 2R target as take-profit.
The order amount is the screener's suggested position value, capped by the user's
per-order USD limit. Orders go through EtoroClient.open_position, so the central
risk gate and the ETORO_MAX_ORDER_USD cap still apply. US market only — eToro does
not list NSE/BSE shares.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

try:
    from .markov_regime import MarkovRegimeFilters, MarkovRegimeResult, _exit_plan, analyze_ticker_markov
except ImportError:
    from markov_regime import MarkovRegimeFilters, MarkovRegimeResult, _exit_plan, analyze_ticker_markov  # type: ignore


@dataclass
class EtoroOrderPlan:
    ticker: str
    symbol: str
    decision: str            # "Eligible" | "Caution"
    signal: float
    last_price: float
    stop: float
    take_profit: Optional[float]
    amount_usd: float
    skip_reason: str = ""
    flags: list[str] = field(default_factory=list)

    @property
    def ready(self) -> bool:
        return not self.skip_reason


def etoro_symbol(raw_ticker: str) -> str:
    """Yahoo-style US ticker → eToro symbol (BRK-B → BRK.B). Exchange suffixes are dropped."""
    sym = (raw_ticker or "").strip().upper()
    for suffix in (".NS", ".BO", ".US"):
        if sym.endswith(suffix):
            sym = sym[: -len(suffix)]
    return sym.replace("-", ".")


def _decision(status: str) -> str:
    if status.startswith("Eligible"):
        return "Eligible"
    if status.startswith("Caution"):
        return "Caution"
    return "Avoid"


def build_order_plans(
    results: Iterable[MarkovRegimeResult],
    *,
    market: str,
    max_amount_usd: float,
    min_amount_usd: float = 10.0,
    include_caution: bool = False,
    use_take_profit: bool = True,
    held_symbols: Optional[set[str]] = None,
) -> list[EtoroOrderPlan]:
    """Turn screener rows into eToro order plans. Non-ready plans carry a skip_reason."""
    if (market or "").upper() != "US":
        return []
    held = {s.upper() for s in (held_symbols or set())}
    plans: list[EtoroOrderPlan] = []
    for r in results:
        decision = _decision(r.risk_status or "")
        if decision == "Avoid" or (decision == "Caution" and not include_caution):
            continue
        signal = r.signal_nd if r.forecast_days > 1 else r.signal_1d
        sym = etoro_symbol(r.raw_ticker)
        # eToro buys fractional shares, so size from the planned $ risk and the stop distance
        # instead of the screener's whole-share count (which rounds expensive stocks to 0).
        risk_per_share = float(r.last_price) - float(r.stop_price or 0.0)
        by_risk = (float(r.planned_risk_amount or 0.0) * float(r.last_price) / risk_per_share
                   if risk_per_share > 0 and r.stop_price else float(r.suggested_position_value or 0.0))
        amount = round(min(by_risk, float(max_amount_usd)), 2)
        tp = float(r.target_2r) if use_take_profit and r.target_2r and r.target_2r > r.last_price else None
        plan = EtoroOrderPlan(
            ticker=r.ticker, symbol=sym, decision=decision, signal=round(float(signal), 3),
            last_price=float(r.last_price), stop=float(r.stop_price), take_profit=tp,
            amount_usd=amount, flags=list(r.risk_flags or []),
        )
        if signal <= 0:
            plan.skip_reason = "signal is not bullish"
        elif not r.stop_price or r.stop_price <= 0 or r.stop_price >= r.last_price:
            plan.skip_reason = "no valid ATR stop below price"
        elif sym in held:
            plan.skip_reason = "already holding on eToro"
        elif amount < min_amount_usd:
            plan.skip_reason = f"size ${amount:,.2f} below ${min_amount_usd:,.0f} minimum"
        plans.append(plan)
    return plans


def place_plans(client: Any, plans: Iterable[EtoroOrderPlan], *, dry_run: bool,
                source: str = "markov_regime") -> list[tuple[EtoroOrderPlan, Any]]:
    """Send each ready plan through EtoroClient.open_position. Returns (plan, OrderResult) pairs."""
    out = []
    for plan in plans:
        if not plan.ready:
            continue
        res = client.open_position(plan.symbol, amount_usd=plan.amount_usd, stop_loss=plan.stop,
                                   take_profit=plan.take_profit, source=source, dry_run=dry_run)
        out.append((plan, res))
    return out


@dataclass
class EtoroOpenPosition:
    position_id: int
    symbol: str
    units: float
    amount_usd: float
    entry_price: float
    stop_loss: float          # 0 if no stop was set
    current_price: float
    bid: float                # live eToro bid
    ask: float                # live eToro ask
    spread_pct: float         # (ask-bid)/mid × 100 — actual round-trip cost
    pnl_pct: float            # gross P&L % from entry to current mid
    net_pnl_pct: float        # gross P&L minus round-trip spread cost
    markov_state: str         # Bull / Sideways / Bear / Unknown
    exit_plan: str            # checklist from _exit_plan (spread-adjusted target)
    exit_status: str          # HOLD | TAKE_PROFIT | CUT_LOSS | REGIME_EXIT | UNKNOWN


_EXIT_TARGET_PCT = 3.0
_EXIT_HOLD_DAYS_MAX = 15


def fetch_etoro_closes(client: Any, symbol: str) -> "Optional[Any]":
    """
    Fetch up to 1000 daily candles from eToro for ``symbol`` and return
    a DataFrame with Open/High/Low/Close/Volume columns (oldest first).
    Returns None on any error so callers can fall back to Yahoo Finance.
    eToro supports at most ~4 years of daily data at this resolution.
    """
    try:
        df = client.candles(symbol, interval="OneDay", count=1000)
        if df is None or df.empty or "Close" not in df.columns:
            return None
        return df
    except Exception:
        return None


def _position_exit_status(
    entry: float, current: float, stop: float, markov_state: str,
    spread_pct: float = 0.15,
) -> str:
    if entry <= 0 or current <= 0:
        return "UNKNOWN"
    gross_pct = (current / entry - 1.0) * 100.0
    # Trigger TAKE_PROFIT only when gross move >= net target + spread cost
    if gross_pct >= _EXIT_TARGET_PCT + spread_pct:
        return "TAKE_PROFIT"
    if stop > 0 and current <= stop:
        return "CUT_LOSS"
    if markov_state == "Bear":
        return "REGIME_EXIT"
    return "HOLD"


def fetch_open_positions(
    client: Any,
    *,
    markov_flt: Optional[MarkovRegimeFilters] = None,
    use_etoro_data: bool = False,
    default_spread_pct: float = 0.15,
) -> list[EtoroOpenPosition]:
    """
    Fetch all open LONG positions from eToro and annotate each with:
    - Current price (from eToro rates)
    - Markov regime state (from eToro candles when use_etoro_data=True, else yfinance)
    - Exit plan checklist and exit status

    Skips SHORT positions (not relevant for the Bull signal workflow).
    Returns an empty list when eToro is not configured or returns no data.
    """
    flt = markov_flt or MarkovRegimeFilters(min_signal=0.0, signal_side="any")
    try:
        raw_positions = client.positions()
    except Exception:
        return []

    out: list[EtoroOpenPosition] = []
    for pos in raw_positions:
        if not pos.get("isBuy", True):
            continue   # skip shorts
        iid = int(pos.get("instrumentID", 0))
        if not iid:
            continue
        symbol = client.symbol_for_id(iid)
        entry = float(pos.get("openRate") or 0.0)
        stop = float(pos.get("stopLossRate") or 0.0)
        units = float(pos.get("units") or 0.0)
        amount = float(pos.get("amount") or 0.0)

        # Current price + actual spread from eToro rates
        bid = ask = current = 0.0
        spread_pct = default_spread_pct
        try:
            rate_data = client.rate(iid)
            bid = float(rate_data.get("bid") or 0.0)
            ask = float(rate_data.get("ask") or 0.0)
            last = float(rate_data.get("last") or 0.0)
            # mid = (bid+ask)/2 if both available, else fall back to last
            if bid > 0 and ask > 0:
                mid = (bid + ask) / 2.0
                current = mid
                # spread as % of mid — this is the round-trip cost
                spread_pct = round((ask - bid) / mid * 100.0, 4) if mid > 0 else default_spread_pct
            elif last > 0:
                current = last
        except Exception:
            pass

        pnl_pct     = round((current / entry - 1.0) * 100.0, 2) if entry > 0 and current > 0 else 0.0
        net_pnl_pct = round(pnl_pct - spread_pct, 2)

        # Markov state — use eToro candles or fall back to yfinance
        markov_state = "Unknown"
        try:
            hist_df = fetch_etoro_closes(client, symbol) if use_etoro_data else None
            if use_etoro_data and hist_df is None:
                # eToro fetch failed; silently fall back to Yahoo Finance
                hist_df = None
            r = analyze_ticker_markov(symbol, flt, hist_df=hist_df)
            if r:
                markov_state = r.current_state
        except Exception:
            pass

        # Exit plan uses entry price + actual spread cost
        ep     = _exit_plan(entry, stop if stop > 0 else entry * 0.97, markov_state,
                            spread_pct=spread_pct)
        status = _position_exit_status(entry, current, stop, markov_state,
                                       spread_pct=spread_pct)

        out.append(EtoroOpenPosition(
            position_id=int(pos.get("positionID", 0)),
            symbol=symbol,
            units=units,
            amount_usd=amount,
            entry_price=entry,
            stop_loss=stop,
            current_price=current,
            bid=bid,
            ask=ask,
            spread_pct=spread_pct,
            pnl_pct=pnl_pct,
            net_pnl_pct=net_pnl_pct,
            markov_state=markov_state,
            exit_plan=ep,
            exit_status=status,
        ))
    return out


def held_symbols(client: Any, symbols: Iterable[str]) -> set[str]:
    """Which of these symbols already have an open eToro position."""
    positions = client.positions()
    open_ids = {int(p.get("instrumentID", -1)) for p in positions}
    held = set()
    for sym in symbols:
        try:
            if client.instrument_id(sym) in open_ids:
                held.add(sym.upper())
        except Exception:
            continue
    return held
