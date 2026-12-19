"""eToro Public API client: open and close positions through the central risk gate.

Endpoints (https://public-api.etoro.com, docs at https://api-portal.etoro.com):
  open      POST /api/v2/trading/execution[/demo]/orders
  close     POST /api/v1/trading/execution[/demo]/market-close-orders/positions/{positionId}
  lookup    GET  /api/v2/trading/info[/demo]/orders:lookup?orderId=…
  portfolio GET  /api/v1/trading/info/portfolio  (demo: /api/v1/trading/info/demo/portfolio)
  search    GET  /api/v2/market-data/instruments?symbols=AAPL
  rates     GET  /api/v1/market-data/instruments/rates?instrumentIds=…
  candles   GET  /api/v1/market-data/instruments/{id}/history/candles/{asc|desc}/{interval}/{count≤1000}
            (daily history reaches back only ~1000 sessions; weekly to ~2010 for NSDQ100/QQQ)

Settings (env first, then .streamlit/secrets.toml section [etoro]):
  ETORO_API_KEY      / api_key        public API key
  ETORO_USER_KEY     / user_key       user key — issued per environment (demo key ≠ real key)
  ETORO_ENV          / env            "demo" (default) or "real"
  ETORO_MAX_ORDER_USD/ max_order_usd  hard cap on one order's exposure (amount × leverage), default 100
  ETORO_MAX_LEVERAGE / max_leverage   highest leverage any order may use, default 1 (no leverage)
  ETORO_MAX_ACCOUNT_PCT / max_account_pct  one order's exposure may not exceed this share of the
                                      account (cash + invested), default 0.25; unknown account = blocked
  ETORO_USD_INR      / usd_inr        FX used to express eToro orders in ₹ for the shared
                                      daily risk-gate limits, default 85

Safety rules:
  * Every opening order (buy or sellShort) is checked by risk_gate.check_order as a
    risk-increasing order (kill switch, per-order value, daily count and daily value),
    plus the USD exposure cap, the leverage cap and the account-share cap above.
    Closes are always allowed.
  * Leverage > 1 and short sells require a stop-loss on the correct side of the price.
  * The real account is used only when env == "real"; the default is demo.
  * A 200 from eToro means "accepted", not "filled": use wait_for_order() to confirm.
"""

from __future__ import annotations

import json
import os
import sys
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Optional

import requests

try:
    from . import risk_gate
except ImportError:  # run as a top-level module
    import risk_gate

BASE_URL = "https://public-api.etoro.com"
TIMEOUT = 15
FILLED, PARTIAL = 3, 5
REJECTED = (4, 10)
TERMINAL = (3, 4, 5, 7, 8, 9, 10)


class EtoroError(RuntimeError):
    pass


def _setting(name: str, default: Optional[str] = None) -> Optional[str]:
    env = os.environ.get(f"ETORO_{name.upper()}")
    if env not in (None, ""):
        return env
    try:
        import streamlit as st

        block = st.secrets.get("etoro", {})
        getter = getattr(block, "get", None)
        if callable(getter):
            val = getter(name.lower())
            if val not in (None, ""):
                return str(val)
    except Exception:
        pass
    return default


def _float(name: str, default: float) -> float:
    try:
        return float(_setting(name, str(default)))
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class EtoroSettings:
    api_key: str = ""
    user_key: str = ""
    env: str = "demo"
    max_order_usd: float = 100.0
    usd_inr: float = 85.0
    max_leverage: int = 1
    max_account_pct: float = 0.25

    @classmethod
    def load(cls) -> "EtoroSettings":
        env = (_setting("env", "demo") or "demo").strip().lower()
        return cls(
            api_key=_setting("api_key", "") or "",
            user_key=_setting("user_key", "") or "",
            env="real" if env == "real" else "demo",
            max_order_usd=_float("max_order_usd", 100.0),
            usd_inr=_float("usd_inr", 85.0),
            max_leverage=max(1, int(_float("max_leverage", 1))),
            max_account_pct=min(1.0, max(0.0, _float("max_account_pct", 0.25))),
        )

    @property
    def configured(self) -> bool:
        return bool(self.api_key and self.user_key)

    @property
    def is_real(self) -> bool:
        return self.env == "real"


@dataclass
class OrderResult:
    ok: bool
    message: str
    env: str = "demo"
    symbol: str = ""
    instrument_id: Optional[int] = None
    order_id: Optional[int] = None
    reference_id: Optional[str] = None
    payload: dict[str, Any] = field(default_factory=dict)
    price: Optional[float] = None
    exposure_usd: Optional[float] = None


class EtoroClient:
    def __init__(self, settings: Optional[EtoroSettings] = None, session: Optional[requests.Session] = None):
        self.settings = settings or EtoroSettings.load()
        self.session = session or requests.Session()
        self._instrument_cache: dict[str, int] = {}
        self._id_cache: dict[int, str] = {}   # reverse: instrumentID → symbol

    # ── HTTP ────────────────────────────────────────────────────────────────
    def _request(self, method: str, path: str, *, params: Optional[dict] = None,
                 body: Optional[dict] = None, request_id: Optional[str] = None) -> Any:
        if not self.settings.configured:
            raise EtoroError("eToro keys missing: set ETORO_API_KEY and ETORO_USER_KEY (or [etoro] in secrets.toml)")
        request_id = request_id or str(uuid.uuid4())
        headers = {
            "x-api-key": self.settings.api_key,
            "x-user-key": self.settings.user_key,
            "x-request-id": request_id,
            "Content-Type": "application/json",
        }
        resp = None
        # One retry on a network error, reusing the same x-request-id (eToro's idempotency key),
        # so a lost response can never create a second order.
        for attempt in range(2):
            try:
                resp = self.session.request(method, BASE_URL + path, headers=headers, params=params,
                                            json=body, timeout=TIMEOUT)
                break
            except (requests.ConnectionError, requests.Timeout) as exc:
                if attempt == 1:
                    raise EtoroError(f"network error calling eToro: {exc}") from exc
                time.sleep(1)
        assert resp is not None
        if resp.status_code == 429:
            raise EtoroError(f"eToro rate limit hit; retry after {resp.headers.get('Retry-After', '60')}s")
        try:
            data = resp.json() if resp.content else {}
        except ValueError:
            data = {"raw": resp.text[:300]}
        if resp.status_code >= 400:
            detail = ""
            if isinstance(data, dict):
                detail = (data.get("detail") or data.get("title") or data.get("errorMessage")
                          or data.get("errorCode") or data.get("raw") or "")
            raise EtoroError(f"eToro HTTP {resp.status_code}: {detail or 'request failed'}")
        return data

    def _p(self, real: str, demo: str) -> str:
        return real if self.settings.is_real else demo

    # ── Market data ─────────────────────────────────────────────────────────
    def instrument_id(self, symbol: str) -> int:
        sym = symbol.strip().upper()
        if sym in self._instrument_cache:
            return self._instrument_cache[sym]
        data = self._request("GET", "/api/v2/market-data/instruments", params={"symbols": sym})
        results = data.get("results") or []
        exact = [r for r in results if str(r.get("symbol", "")).upper() == sym] or results
        if not exact:
            raise EtoroError(f"eToro has no instrument for symbol {sym}")
        iid = int(exact[0]["instrumentId"])
        self._instrument_cache[sym] = iid
        self._id_cache[iid] = sym
        return iid

    def symbol_for_id(self, instrument_id: int) -> str:
        """Return the ticker symbol for a known instrument ID.
        Falls back to the numeric ID as a string when the symbol cannot be resolved.
        """
        iid = int(instrument_id)
        if iid in self._id_cache:
            return self._id_cache[iid]
        try:
            data = self._request("GET", "/api/v2/market-data/instruments",
                                 params={"instrumentIds": str(iid)})
            results = data.get("results") or []
            if results:
                sym = str(results[0].get("symbol", "")).upper()
                if sym:
                    self._instrument_cache[sym] = iid
                    self._id_cache[iid] = sym
                    return sym
        except EtoroError:
            pass
        return str(iid)

    def rate(self, instrument_id: int) -> dict[str, float]:
        data = self._request("GET", "/api/v1/market-data/instruments/rates",
                             params={"instrumentIds": str(instrument_id)})
        for r in data.get("rates") or []:
            if int(r.get("instrumentID", -1)) == int(instrument_id):
                return {"bid": float(r["bid"]), "ask": float(r["ask"]),
                        "last": float(r.get("lastExecution") or 0) or None}
        raise EtoroError(f"no rate returned for instrument {instrument_id}")

    CANDLE_INTERVALS = ("OneMinute", "FiveMinutes", "TenMinutes", "FifteenMinutes", "ThirtyMinutes",
                        "OneHour", "FourHours", "OneDay", "OneWeek")

    def candles(self, symbol_or_id: Any, interval: str = "OneDay", count: int = 1000,
                drop_weekends: bool = True) -> "Any":
        """OHLCV history as a DataFrame (Open/High/Low/Close/Volume, date index, oldest first).

        eToro returns at most 1000 candles per call and no paging, so OneDay covers ~4 years only.
        Index CFDs such as NSDQ100 also trade at weekends and their day runs 00:00–24:00 UTC, so
        weekend bars are dropped by default (otherwise a 250-bar SMA spans < 1 year and volatility
        is understated). Daily closes are eToro's own prices, not the official 16:00 ET close.
        """
        import pandas as pd

        if interval not in self.CANDLE_INTERVALS:
            raise EtoroError(f"interval must be one of {self.CANDLE_INTERVALS}")
        count = max(1, min(int(count), 1000))
        iid = symbol_or_id if isinstance(symbol_or_id, int) else self.instrument_id(str(symbol_or_id))
        data = self._request("GET", f"/api/v1/market-data/instruments/{int(iid)}/history/candles/desc/{interval}/{count}")
        groups = data.get("candles") or []
        rows = (groups[0].get("candles") if groups else None) or []
        cols = ["Open", "High", "Low", "Close", "Volume"]
        if not rows:
            return pd.DataFrame(columns=cols)
        df = pd.DataFrame(rows)
        ts = pd.to_datetime(df["fromDate"], utc=True).dt.tz_localize(None)
        if interval in ("OneDay", "OneWeek"):
            ts = ts.dt.normalize()
        df.index = pd.DatetimeIndex(ts, name="Date")
        df = df.rename(columns={"open": "Open", "high": "High", "low": "Low", "close": "Close", "volume": "Volume"})
        df = df[cols].apply(pd.to_numeric, errors="coerce").sort_index()
        if drop_weekends and interval != "OneWeek":
            df = df[df.index.dayofweek < 5]
        return df[~df.index.duplicated(keep="last")]

    # ── Account ─────────────────────────────────────────────────────────────
    def portfolio(self) -> dict[str, Any]:
        data = self._request("GET", self._p("/api/v1/trading/info/portfolio",
                                            "/api/v1/trading/info/demo/portfolio"))
        return data.get("clientPortfolio") or {}

    def positions(self) -> list[dict[str, Any]]:
        return list(self.portfolio().get("positions") or [])

    def account_equity(self) -> float:
        """Cash plus invested amount of open positions (USD). Raises EtoroError if unknown."""
        p = self.portfolio()
        credit = p.get("credit")
        if credit is None:
            raise EtoroError("account cash (credit) not returned by eToro")
        return float(credit) + sum(float(x.get("amount") or 0.0) for x in p.get("positions") or [])

    def lookup_order(self, order_id: int) -> dict[str, Any]:
        return self._request("GET", self._p("/api/v2/trading/info/orders:lookup",
                                            "/api/v2/trading/info/demo/orders:lookup"),
                             params={"orderId": int(order_id)})

    def wait_for_order(self, order_id: int, timeout: float = 20.0, poll: float = 1.0) -> dict[str, Any]:
        """Poll the order until it reaches a final status (or timeout). Returns the last lookup."""
        deadline = time.monotonic() + timeout
        info: dict[str, Any] = {}
        while True:
            try:
                info = self.lookup_order(order_id)
            except EtoroError as exc:
                # A just-accepted order can return 404 for a moment before it is visible.
                if "HTTP 404" not in str(exc) or time.monotonic() >= deadline:
                    raise
                info = {}
            if int((info.get("status") or {}).get("id", 0)) in TERMINAL or time.monotonic() >= deadline:
                return info
            time.sleep(poll)

    # ── Orders ──────────────────────────────────────────────────────────────
    def open_position(
        self,
        symbol: str,
        *,
        amount_usd: Optional[float] = None,
        units: Optional[float] = None,
        short: bool = False,
        leverage: int = 1,
        stop_loss: Optional[float] = None,
        take_profit: Optional[float] = None,
        source: str = "etoro",
        dry_run: bool = False,
    ) -> OrderResult:
        """Open a market position (buy, or sellShort when short=True) after the risk checks."""
        sym = symbol.strip().upper()
        env = self.settings.env
        side = "sellShort" if short else "buy"

        def fail(msg: str, **kw: Any) -> OrderResult:
            return OrderResult(False, msg, env=env, symbol=sym, **kw)

        if (amount_usd is None) == (units is None):
            return fail("give exactly one of amount_usd or units")
        if (amount_usd is not None and amount_usd <= 0) or (units is not None and units <= 0):
            return fail("order size must be > 0")
        leverage = int(leverage or 1)
        if leverage < 1:
            return fail("leverage must be >= 1")
        if leverage > self.settings.max_leverage:
            return fail(f"leverage {leverage} above the allowed maximum {self.settings.max_leverage} "
                        "(ETORO_MAX_LEVERAGE)")
        if (leverage > 1 or short) and not stop_loss:
            return fail("a stop-loss is required for leverage > 1 and for short positions")

        try:
            iid = self.instrument_id(sym)
            quote = self.rate(iid)
        except EtoroError as exc:
            return fail(str(exc))
        price = quote["bid"] if short else quote["ask"]
        if not price or price <= 0:
            return fail("no valid price from eToro", instrument_id=iid)

        if stop_loss:
            if not short and stop_loss >= price:
                return fail(f"stop-loss {stop_loss} must be below the buy price {price}", instrument_id=iid, price=price)
            if short and stop_loss <= price:
                return fail(f"stop-loss {stop_loss} must be above the short price {price}", instrument_id=iid, price=price)
        if take_profit:
            if (not short and take_profit <= price) or (short and take_profit >= price):
                return fail(f"take-profit {take_profit} is on the wrong side of the price {price}",
                            instrument_id=iid, price=price)

        invested = float(amount_usd) if amount_usd is not None else float(units) * price
        exposure = invested * leverage
        if exposure > self.settings.max_order_usd:
            return fail(f"exposure ${exposure:,.2f} > eToro cap ${self.settings.max_order_usd:,.2f} "
                        "(ETORO_MAX_ORDER_USD)", instrument_id=iid, price=price, exposure_usd=exposure)
        try:
            equity = self.account_equity()
        except EtoroError as exc:
            return fail(f"account size unknown, order blocked: {exc}", instrument_id=iid, price=price,
                        exposure_usd=exposure)
        account_cap = equity * self.settings.max_account_pct
        if exposure > account_cap:
            return fail(f"exposure ${exposure:,.2f} > {self.settings.max_account_pct:.0%} of account "
                        f"${equity:,.2f} (ETORO_MAX_ACCOUNT_PCT)", instrument_id=iid, price=price,
                        exposure_usd=exposure)

        payload: dict[str, Any] = {
            "action": "open",
            "transaction": side,
            "instrumentId": iid,
            "orderType": "mkt",
            "leverage": leverage,
            "orderCurrency": "usd",
        }
        if amount_usd is not None:
            payload["amount"] = round(float(amount_usd), 2)
        else:
            payload["units"] = float(units)
        if stop_loss:
            payload["stopLossRate"] = float(stop_loss)
        if take_profit:
            payload["takeProfitRate"] = float(take_profit)

        # Opening any position (long or short) increases risk → "buy" for the gate.
        # The gate works in ₹ and whole quantities, so the order is passed as 1 lot
        # worth its USD exposure converted at usd_inr.
        ticker = f"ETORO:{sym}"
        decision = risk_gate.check_order(ticker, "buy", 1, exposure * self.settings.usd_inr,
                                         order_type="market", source=source)
        if not decision.allowed:
            return fail(f"Blocked by risk gate: {decision.reason}", instrument_id=iid, price=price,
                        exposure_usd=exposure, payload=payload)
        if dry_run:
            return OrderResult(True, f"DRY RUN ({env}): would {side} {sym} exposure ${exposure:,.2f} at ~{price}",
                               env=env, symbol=sym, instrument_id=iid, payload=payload, price=price,
                               exposure_usd=exposure)

        request_id = str(uuid.uuid4())
        path = self._p("/api/v2/trading/execution/orders", "/api/v2/trading/execution/demo/orders")
        try:
            data = self._request("POST", path, body=payload, request_id=request_id)
        except EtoroError as exc:
            msg = str(exc)
            risk_gate.record_order(ticker, "buy", 1, decision, False, msg, source=source)
            return fail(msg, instrument_id=iid, price=price, exposure_usd=exposure, payload=payload,
                        reference_id=request_id)
        order_id = data.get("orderId")
        msg = f"{env.upper()} order accepted: {side} {sym} (orderId {order_id}) — confirm fill with lookup"
        risk_gate.record_order(ticker, "buy", 1, decision, True, msg, source=source)
        return OrderResult(True, msg, env=env, symbol=sym, instrument_id=iid, order_id=order_id,
                           reference_id=data.get("referenceId") or request_id, payload=payload,
                           price=price, exposure_usd=exposure)

    def close_position(self, position_id: int, *, units: Optional[float] = None,
                       instrument_id: Optional[int] = None, source: str = "etoro") -> OrderResult:
        """Close a position fully (units=None) or partly. Never blocked by the kill switch."""
        env = self.settings.env
        try:
            if instrument_id is None:
                match = [p for p in self.positions() if int(p.get("positionID", -1)) == int(position_id)]
                if not match:
                    return OrderResult(False, f"position {position_id} not found in the {env} portfolio", env=env)
                instrument_id = int(match[0]["instrumentID"])
        except EtoroError as exc:
            return OrderResult(False, str(exc), env=env)

        ticker = f"ETORO:{instrument_id}"
        decision = risk_gate.check_order(ticker, "sell", 1, None, order_type="market", source=source)
        # Body key casing differs by environment in eToro's reference: real "InstrumentId", demo "InstrumentID".
        key = "InstrumentId" if self.settings.is_real else "InstrumentID"
        body: dict[str, Any] = {key: int(instrument_id), "UnitsToDeduct": float(units) if units else None}
        path = self._p(f"/api/v1/trading/execution/market-close-orders/positions/{int(position_id)}",
                       f"/api/v1/trading/execution/demo/market-close-orders/positions/{int(position_id)}")
        try:
            data = self._request("POST", path, body=body)
        except EtoroError as exc:
            risk_gate.record_order(ticker, "sell", 1, decision, False, str(exc), source=source)
            return OrderResult(False, str(exc), env=env, instrument_id=instrument_id, payload=body)
        close = data.get("orderForClose") or {}
        msg = f"{env.upper()} close submitted for position {position_id} (orderID {close.get('orderID')})"
        risk_gate.record_order(ticker, "sell", 1, decision, True, msg, source=source)
        return OrderResult(True, msg, env=env, instrument_id=instrument_id, order_id=close.get("orderID"),
                           payload=body)


def describe_status(info: dict[str, Any]) -> str:
    status = info.get("status") or {}
    sid = int(status.get("id", 0))
    text = f"{status.get('name', 'Unknown')} (status {sid})"
    if sid in REJECTED and status.get("errorMessage"):
        text += f": {status['errorMessage']}"
    return text


# ── CLI ────────────────────────────────────────────────────────────────────────

def _main(argv: list[str]) -> int:
    import argparse

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="eToro orders via StockSight risk gate (demo unless ETORO_ENV=real)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    q = sub.add_parser("quote"); q.add_argument("symbol")
    sub.add_parser("positions")
    for name in ("buy", "short"):
        o = sub.add_parser(name)
        o.add_argument("symbol")
        g = o.add_mutually_exclusive_group(required=True)
        g.add_argument("--amount", type=float, help="USD to invest")
        g.add_argument("--units", type=float)
        o.add_argument("--leverage", type=int, default=1)
        o.add_argument("--sl", type=float, help="stop-loss rate")
        o.add_argument("--tp", type=float, help="take-profit rate")
        o.add_argument("--dry-run", action="store_true")
        o.add_argument("--yes", action="store_true", help="required to send an order to the REAL account")
    c = sub.add_parser("close"); c.add_argument("position_id", type=int); c.add_argument("--units", type=float)
    c.add_argument("--yes", action="store_true")
    lk = sub.add_parser("order"); lk.add_argument("order_id", type=int)
    args = ap.parse_args(argv)

    client = EtoroClient()
    s = client.settings
    try:
        if args.cmd == "status":
            killed, why = risk_gate.kill_switch_status()
            print(json.dumps({"env": s.env, "keys_configured": s.configured, "max_order_usd": s.max_order_usd,
                              "usd_inr": s.usd_inr, "kill_switch": killed, "kill_reason": why}, indent=2))
            return 0
        if args.cmd == "quote":
            iid = client.instrument_id(args.symbol)
            print(json.dumps({"symbol": args.symbol.upper(), "instrumentId": iid, **client.rate(iid)}, indent=2))
            return 0
        if args.cmd == "positions":
            for p in client.positions():
                print(f"{p.get('positionID')}  inst {p.get('instrumentID')}  {'LONG' if p.get('isBuy') else 'SHORT'}"
                      f"  units {p.get('units')}  ${p.get('amount')}  open {p.get('openRate')}"
                      f"  x{p.get('leverage')}  SL {p.get('stopLossRate')}")
            return 0
        if args.cmd == "order":
            print(json.dumps(client.lookup_order(args.order_id), indent=2))
            return 0
        if args.cmd in ("buy", "short", "close") and s.is_real and not getattr(args, "dry_run", False) and not args.yes:
            print("Refusing: ETORO_ENV=real. Re-run with --yes to send a REAL-money order.")
            return 2
        if args.cmd == "close":
            res = client.close_position(args.position_id, units=args.units, source="etoro_cli")
            print(res.message)
            return 0 if res.ok else 1
        res = client.open_position(args.symbol, amount_usd=args.amount, units=args.units, short=args.cmd == "short",
                                   leverage=args.leverage, stop_loss=args.sl, take_profit=args.tp,
                                   source="etoro_cli", dry_run=args.dry_run)
        print(res.message)
        if res.ok and res.order_id:
            print("Fill:", describe_status(client.wait_for_order(int(res.order_id))))
        return 0 if res.ok else 1
    except EtoroError as exc:
        print(f"Error: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
