"""eToro test helper — one-line checks for the eToro client, executor and kill switch.

Keys are read from .streamlit/secrets.toml [etoro] (environment variables ETORO_* override),
so nothing has to be pasted on the command line. Everything is read-only or a dry run unless
--execute is given; on the REAL account --execute also needs --yes-real.

Examples (from the repo root, PowerShell):
  .venv\\Scripts\\python.exe scripts\\etoro_check.py status
  .venv\\Scripts\\python.exe scripts\\etoro_check.py quote QQQ
  .venv\\Scripts\\python.exe scripts\\etoro_check.py positions
  .venv\\Scripts\\python.exe scripts\\etoro_check.py preview QQQ --amount 50
  .venv\\Scripts\\python.exe scripts\\etoro_check.py signal
  .venv\\Scripts\\python.exe scripts\\etoro_check.py rebalance --target QQQ=100              # dry run
  .venv\\Scripts\\python.exe scripts\\etoro_check.py rebalance --target QQQ=100 --execute    # demo
  .venv\\Scripts\\python.exe scripts\\etoro_check.py rebalance --target QLD=10 --date settle-check --execute --yes-real
  .venv\\Scripts\\python.exe scripts\\etoro_check.py ledger
  .venv\\Scripts\\python.exe scripts\\etoro_check.py kill on "manual test"  |  kill off  |  kill status
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tomllib
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "stocksight"))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

import risk_gate  # noqa: E402
from etoro_client import EtoroClient, EtoroError, EtoroSettings  # noqa: E402
from etoro_executor import ExecutionPolicy, load_ledger, rebalance  # noqa: E402


def settings() -> EtoroSettings:
    block: dict = {}
    path = ROOT / ".streamlit" / "secrets.toml"
    if path.exists():
        block = tomllib.loads(path.read_text(encoding="utf-8")).get("etoro", {}) or {}

    def get(name: str, default):
        env = os.environ.get(f"ETORO_{name.upper()}")
        val = env if env not in (None, "") else block.get(name, default)
        return default if val in (None, "") else val

    env = str(get("env", "demo")).strip().lower()
    return EtoroSettings(
        api_key=str(get("api_key", "")).strip(), user_key=str(get("user_key", "")).strip(),
        env="real" if env == "real" else "demo",
        max_order_usd=float(get("max_order_usd", 100.0)), usd_inr=float(get("usd_inr", 85.0)),
        max_leverage=max(1, int(float(get("max_leverage", 1)))),
        max_account_pct=float(get("max_account_pct", 0.25)),
    )


def banner(s: EtoroSettings) -> None:
    print(f"[{'REAL ACCOUNT — real money' if s.is_real else 'DEMO account'}]")


def cmd_status(c: EtoroClient, a) -> int:
    s = c.settings
    banner(s)
    killed, why = risk_gate.kill_switch_status()
    count, used = risk_gate.today_buy_usage()
    print(f"keys configured: {s.configured}")
    print(f"caps: max_order_usd ${s.max_order_usd:,.0f} · max_leverage {s.max_leverage} · "
          f"max_account_pct {s.max_account_pct:.0%}")
    try:
        eq = c.account_equity()
        print(f"account ≈ ${eq:,.2f} (cash + invested) → effective per-order cap "
              f"${min(s.max_order_usd, eq * s.max_account_pct):,.2f}")
    except EtoroError as exc:
        print(f"account: unknown ({exc}) — buys would be blocked")
    print(f"kill switch: {'ON — ' + why if killed else 'off'}")
    print(f"risk-gate buys today: {count} (₹{used:,.0f})")
    return 0


def cmd_quote(c: EtoroClient, a) -> int:
    iid = c.instrument_id(a.symbol)
    print(json.dumps({"symbol": a.symbol.upper(), "instrumentId": iid, **c.rate(iid)}, indent=2))
    return 0


def cmd_positions(c: EtoroClient, a) -> int:
    banner(c.settings)
    for p in c.positions():
        print(f"{p.get('positionID')}  inst {p.get('instrumentID'):>6}  {'LONG ' if p.get('isBuy') else 'SHORT'}"
              f"  units {float(p.get('units') or 0):>12.6f}  invested ${float(p.get('amount') or 0):>9,.2f}"
              f"  x{p.get('leverage')}  settlement {p.get('settlementTypeID')}")
    return 0


def cmd_preview(c: EtoroClient, a) -> int:
    banner(c.settings)
    res = c.open_position(a.symbol, amount_usd=a.amount, leverage=a.leverage, source="etoro_check", dry_run=True)
    print(("PASS  " if res.ok else "BLOCK ") + res.message)
    return 0 if res.ok else 1


def cmd_signal(c: EtoroClient, a) -> int:
    import yfinance as yf
    from position_trading_v3 import TIER_INSTRUMENT, V3Config, dual_source_decision

    et = c.candles(28, "OneDay")["Close"]  # eToro NSDQ100, weekend bars dropped
    ref = yf.Ticker("^NDX").history(period="5y")["Close"]
    ref.index = ref.index.tz_localize(None).normalize()
    d = dual_source_decision(et, ref, V3Config())
    name = lambda t: TIER_INSTRUMENT[t] if t is not None else "–"  # noqa: E731
    print(f"date {d['date'].date() if d['date'] is not None else '–'} · eToro → {name(d['etoro_tier'])} · "
          f"Yahoo → {name(d['reference_tier'])} · {'CONFIRMED' if d['confirmed'] else 'NOT confirmed'} ({d['reason']})")
    print("v3 failed validation — this is information, not a buy recommendation.")
    return 0


def cmd_rebalance(c: EtoroClient, a) -> int:
    s = c.settings
    banner(s)
    if a.execute and s.is_real and not a.yes_real:
        print("Refusing: REAL account. Add --yes-real to send real-money orders.")
        return 2
    targets = {}
    for item in a.target or []:
        sym, _, val = item.partition("=")
        targets[sym.strip().upper()] = float(val)
    policy = ExecutionPolicy(max_strategy_usd=a.cap, instruments=tuple(x.upper() for x in a.instruments),
                             expected_settlement=a.expect_settlement.upper())
    rep = rebalance(c, a.strategy, a.date, targets, policy, data_timestamp=datetime.now(timezone.utc),
                    signal_confirmed=not a.unconfirmed, dry_run=not a.execute)
    print(f"status: {rep.status} · ok: {rep.ok}")
    print(f"holdings before: {rep.holdings_before}")
    for t in rep.trades:
        extra = f" · {t.get('status', '')} · settlement {t.get('settlement', '')}" if t.get("status") else ""
        print(f"  {t['side']:4} {t['symbol']:5} ${t['usd']:>8,.2f}  ok={t['ok']}  {t['message']}{extra}")
    if rep.holdings_after:
        print(f"holdings after:  {rep.holdings_after}")
    for m in rep.messages:
        print("·", m)
    return 0 if rep.ok else 1


def cmd_ledger(c, a) -> int:
    print(json.dumps(load_ledger(a.strategy), indent=2, default=str))
    return 0


def cmd_kill(c, a) -> int:
    if a.action == "on":
        risk_gate.trip_kill_switch(a.reason or "manual (etoro_check)")
    elif a.action == "off":
        risk_gate.reset_kill_switch()
    killed, why = risk_gate.kill_switch_status()
    print(f"kill switch: {'ON — ' + why if killed else 'off'}")
    return 0


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    p = sub.add_parser("quote"); p.add_argument("symbol")
    sub.add_parser("positions")
    p = sub.add_parser("preview"); p.add_argument("symbol"); p.add_argument("--amount", type=float, required=True)
    p.add_argument("--leverage", type=int, default=1)
    sub.add_parser("signal")
    p = sub.add_parser("rebalance")
    p.add_argument("--target", action="append", help="SYMBOL=USD, repeatable; omitted owned symbols go to 0")
    p.add_argument("--strategy", default="etoro_check_test")
    p.add_argument("--date", default=date.today().isoformat(), help="signal date / run key (one run per key)")
    p.add_argument("--cap", type=float, default=150.0, help="strategy exposure cap in USD")
    p.add_argument("--instruments", nargs="+", default=["QQQ", "QLD", "TQQQ"])
    p.add_argument("--expect-settlement", default="REAL")
    p.add_argument("--unconfirmed", action="store_true", help="simulate a signal the second source did not confirm")
    p.add_argument("--execute", action="store_true", help="send orders (default: dry run)")
    p.add_argument("--yes-real", action="store_true", help="required with --execute on the REAL account")
    p = sub.add_parser("ledger"); p.add_argument("--strategy", default="etoro_check_test")
    p = sub.add_parser("kill"); p.add_argument("action", choices=["on", "off", "status"]); p.add_argument("reason", nargs="?")
    a = ap.parse_args(argv)

    client = None
    if a.cmd not in ("ledger", "kill"):
        client = EtoroClient(settings())
        if not client.settings.configured:
            print("eToro keys missing in .streamlit/secrets.toml [etoro] (or ETORO_API_KEY / ETORO_USER_KEY).")
            return 2
    handler = {"status": cmd_status, "quote": cmd_quote, "positions": cmd_positions, "preview": cmd_preview,
               "signal": cmd_signal, "rebalance": cmd_rebalance, "ledger": cmd_ledger, "kill": cmd_kill}[a.cmd]
    try:
        return handler(client, a)
    except EtoroError as exc:
        print(f"eToro error: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
