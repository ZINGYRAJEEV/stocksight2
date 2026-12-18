"""Central pre-trade risk gate for every live broker order.

All live orders go through `breeze_data._place_order`, which calls `check_order`
before anything is sent and `record_order` afterwards. Strategy code cannot
skip it, and nothing here imports strategy code.

Rules
-----
* BUY (risk-increasing) orders are blocked when:
  - the kill switch is on (env STOCKSIGHT_KILL_SWITCH=1, or the file
    <risk dir>/KILL_SWITCH exists — `trip_kill_switch` creates it and it stays
    on until `reset_kill_switch` is called),
  - no reference price is known (unknown is never a pass),
  - order value > STOCKSIGHT_MAX_ORDER_VALUE (default ₹2,00,000),
  - today's accepted BUY orders >= STOCKSIGHT_MAX_BUY_ORDERS_PER_DAY (default 20),
  - today's accepted BUY value + this order > STOCKSIGHT_MAX_DAILY_BUY_VALUE (default ₹10,00,000).
* SELL orders (exits, stop-losses, square-offs) are never blocked by the kill
  switch or value limits, so positions can always be reduced. Every order,
  BUY or SELL, must have 1 <= quantity <= STOCKSIGHT_MAX_ORDER_QTY (default 10,000).
* Every check and every broker result is appended to
  <risk dir>/orders-YYYY-MM-DD.jsonl (IST date) as an audit trail.

Risk dir: STOCKSIGHT_RISK_DIR, default <repo>/output/risk_gate.
Limits may also be set in .streamlit/secrets.toml under [risk] using the same
names in lower case without the STOCKSIGHT_ prefix (e.g. max_order_value = 150000).
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

IST = timezone(timedelta(hours=5, minutes=30))
_TRUE = ("1", "true", "yes", "on")


def _setting(name: str, default: Optional[str] = None) -> Optional[str]:
    env = os.environ.get(f"STOCKSIGHT_{name.upper()}")
    if env not in (None, ""):
        return env
    try:
        import streamlit as st

        block = st.secrets.get("risk", {})
        getter = getattr(block, "get", None)
        if callable(getter):
            val = getter(name.lower())
            if val not in (None, ""):
                return str(val)
    except Exception:
        pass
    return default


def _float_setting(name: str, default: float) -> float:
    try:
        return float(_setting(name, str(default)))
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class RiskLimits:
    max_order_value: float = 200_000.0
    max_order_qty: int = 10_000
    max_buy_orders_per_day: int = 20
    max_daily_buy_value: float = 1_000_000.0

    @classmethod
    def from_settings(cls) -> "RiskLimits":
        d = cls()
        return cls(
            max_order_value=_float_setting("max_order_value", d.max_order_value),
            max_order_qty=int(_float_setting("max_order_qty", d.max_order_qty)),
            max_buy_orders_per_day=int(_float_setting("max_buy_orders_per_day", d.max_buy_orders_per_day)),
            max_daily_buy_value=_float_setting("max_daily_buy_value", d.max_daily_buy_value),
        )


@dataclass(frozen=True)
class GateDecision:
    allowed: bool
    reason: str
    order_value: Optional[float] = None


def risk_dir() -> Path:
    override = os.environ.get("STOCKSIGHT_RISK_DIR")
    path = Path(override) if override else Path(__file__).resolve().parents[1] / "output" / "risk_gate"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _today() -> str:
    return datetime.now(IST).date().isoformat()


def _log_path(day: Optional[str] = None) -> Path:
    return risk_dir() / f"orders-{day or _today()}.jsonl"


def _append(event: dict[str, Any]) -> None:
    event = {"ts": datetime.now(IST).isoformat(timespec="seconds"), **event}
    try:
        with _log_path().open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(event, default=str) + "\n")
    except OSError:
        pass  # logging must never block a risk-reducing order


def _today_events() -> list[dict[str, Any]]:
    path = _log_path()
    if not path.exists():
        return []
    events = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return events


# ── Kill switch ──────────────────────────────────────────────────────────────

def _kill_file() -> Path:
    return risk_dir() / "KILL_SWITCH"


def kill_switch_status() -> tuple[bool, str]:
    if str(os.environ.get("STOCKSIGHT_KILL_SWITCH", "")).lower() in _TRUE:
        return True, "env STOCKSIGHT_KILL_SWITCH is on"
    path = _kill_file()
    if path.exists():
        reason = path.read_text(encoding="utf-8").strip() or "kill-switch file present"
        return True, reason
    return False, ""


def trip_kill_switch(reason: str) -> None:
    """Block all new BUY orders until reset_kill_switch() is called. Exits stay allowed."""
    _kill_file().write_text(f"{datetime.now(IST).isoformat(timespec='seconds')} {reason}", encoding="utf-8")
    _append({"event": "kill_switch_tripped", "reason": reason})


def reset_kill_switch() -> None:
    path = _kill_file()
    if path.exists():
        path.unlink()
    _append({"event": "kill_switch_reset"})


# ── Capital ──────────────────────────────────────────────────────────────────

def trading_capital() -> Optional[float]:
    """Capital to size automated live orders with (STOCKSIGHT_TRADING_CAPITAL or [risk] trading_capital)."""
    raw = _setting("trading_capital")
    try:
        value = float(raw) if raw is not None else None
    except ValueError:
        return None
    return value if value and value > 0 else None


# ── Checks ───────────────────────────────────────────────────────────────────

def today_buy_usage() -> tuple[int, float]:
    """(accepted BUY orders today, their total value)."""
    count, value = 0, 0.0
    for e in _today_events():
        if e.get("event") == "order_result" and e.get("action") == "buy" and e.get("ok"):
            count += 1
            value += float(e.get("order_value") or 0.0)
    return count, value


def check_order(
    raw_ticker: str,
    action: str,
    quantity: int,
    ref_price: Optional[float],
    *,
    order_type: str = "market",
    source: str = "",
    limits: Optional[RiskLimits] = None,
) -> GateDecision:
    limits = limits or RiskLimits.from_settings()
    action = action.lower()
    value = float(quantity) * float(ref_price) if ref_price and ref_price > 0 else None

    def decide(allowed: bool, reason: str) -> GateDecision:
        _append({
            "event": "check", "allowed": allowed, "reason": reason, "ticker": raw_ticker, "action": action,
            "qty": quantity, "ref_price": ref_price, "order_value": value, "order_type": order_type, "source": source,
        })
        return GateDecision(allowed, reason, value)

    if quantity < 1 or quantity > limits.max_order_qty:
        return decide(False, f"quantity {quantity} outside 1..{limits.max_order_qty}")
    if action != "buy":
        return decide(True, "risk-reducing order (sell/stop/exit) allowed")

    killed, why = kill_switch_status()
    if killed:
        return decide(False, f"kill switch on: {why}")
    if value is None:
        return decide(False, "no reference price — cannot size-check the order")
    if value > limits.max_order_value:
        return decide(False, f"order value {value:,.0f} > max {limits.max_order_value:,.0f}")
    count, used = today_buy_usage()
    if count >= limits.max_buy_orders_per_day:
        return decide(False, f"daily BUY order limit reached ({count}/{limits.max_buy_orders_per_day})")
    if used + value > limits.max_daily_buy_value:
        return decide(False, f"daily BUY value {used + value:,.0f} would exceed {limits.max_daily_buy_value:,.0f}")
    return decide(True, "within limits")


def record_order(
    raw_ticker: str, action: str, quantity: int, decision: GateDecision, ok: bool, message: str, source: str = ""
) -> None:
    _append({
        "event": "order_result", "ticker": raw_ticker, "action": action.lower(), "qty": quantity,
        "order_value": decision.order_value, "ok": bool(ok), "message": message, "source": source,
    })


def alert(subject: str, body: str) -> None:
    """Log a risk alert and e-mail it when SMTP is configured. Never raises."""
    _append({"event": "alert", "subject": subject, "body": body})
    try:
        from email_alerts import resolve_smtp_settings, send_plain_email

        if resolve_smtp_settings():
            send_plain_email(subject=f"[StockSight RISK] {subject}", body=body)
    except Exception:
        pass
