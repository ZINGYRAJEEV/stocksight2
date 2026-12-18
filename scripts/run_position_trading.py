#!/usr/bin/env python3
"""Close-only NDX / TQQQ / SQQQ position-trading runner (dry-run/paper)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "stocksight"))

from position_trading_paper import default_account_path  # noqa: E402
from position_trading_screener import run_position_in_app  # noqa: E402


def _breadth_pct(value: str) -> float:
    pct = float(value)
    if not 0.0 <= pct <= 100.0:
        raise argparse.ArgumentTypeError("breadth must be between 0 and 100")
    return pct


def main() -> int:
    parser = argparse.ArgumentParser(description="StockSight NDX position trading (v2.0 rules)")
    parser.add_argument("--once", action="store_true", help="Evaluate latest close once")
    parser.add_argument("--backtest", action="store_true", help="Run deterministic backtest")
    parser.add_argument("--account", type=float, default=100_000.0)
    parser.add_argument("--mode", choices=("dry_run", "paper", "live"), default="dry_run")
    parser.add_argument("--live-confirm", default="")
    parser.add_argument("--kill-switch-on", action="store_true")
    parser.add_argument(
        "--breadth-pct", type=_breadth_pct, default=None,
        help="Optional manual % of Nasdaq stocks above their 200d SMA (no data feed is built in)",
    )
    parser.add_argument(
        "--real-etfs", action="store_true",
        help="Backtest on real TQQQ/SQQQ prices (window starts where both exist); implies --backtest",
    )
    parser.add_argument("--etf-source", choices=("yahoo", "polygon"), default="yahoo")
    parser.add_argument("--tqqq-csv", default=None, help="TQQQ daily CSV (Polygon/Massive download)")
    parser.add_argument("--sqqq-csv", default=None, help="SQQQ daily CSV (Polygon/Massive download)")
    parser.add_argument(
        "--paper-step", action="store_true",
        help="Advance the persistent local paper account to the latest close (no broker is contacted)",
    )
    parser.add_argument("--paper-account", default=None, help="Paper ledger path (default output/position_trading_paper/account.json)")
    parser.add_argument("--paper-reset", action="store_true", help="Start a fresh paper account (with --paper-step)")
    parser.add_argument("--paper-cash", type=float, default=100_000.0, help="Starting cash for a new paper account")
    args = parser.parse_args()
    paper_path = Path(args.paper_account) if args.paper_account else _ROOT / default_account_path()

    result = run_position_in_app(
        backtest=args.backtest,
        real_etfs=args.real_etfs,
        paper_step=args.paper_step,
        etf_source=args.etf_source,
        breadth_pct=args.breadth_pct,
        account_value=args.account,
        mode=args.mode,
        live_confirm=args.live_confirm,
        kill_switch_on=args.kill_switch_on,
        paper_account_path=paper_path,
        paper_reset=args.paper_reset,
        paper_cash=args.paper_cash,
        tqqq_csv=args.tqqq_csv,
        sqqq_csv=args.sqqq_csv,
    )
    if not result["ok"]:
        print(result["stderr"], file=sys.stderr)
        return int(result.get("returncode") or 2)

    print(json.dumps(result["payload"], indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
