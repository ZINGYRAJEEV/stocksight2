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

from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

try:
    from .markov_regime import MarkovRegimeResult
except ImportError:
    from markov_regime import MarkovRegimeResult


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
