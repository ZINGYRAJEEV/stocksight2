#!/usr/bin/env python3
"""Close-only NDX / TQQQ / SQQQ position-trading runner (dry-run/paper)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "stocksight"))

from position_trading_analytics import build_analytics  # noqa: E402
from position_trading_paper import (  # noqa: E402
    PaperAccountError,
    account_nav,
    account_summary,
    default_account_path,
    load_account,
    new_account,
    prices_on_date,
    save_account,
    step_account,
)
from position_trading_provider import (  # noqa: E402
    PolygonPositionProvider,
    YahooPositionProvider,
    load_ohlcv_csv,
)
from position_trading_strategy import (  # noqa: E402
    PositionTradingConfig,
    compare_proxy_to_real,
    evaluate_position,
    latest_aligned_value,
    run_position_backtest,
)
from position_trading_execution import ExecutionConfig, reconcile_allocation, validate_execution_config  # noqa: E402


def _breadth_pct(value: str) -> float:
    pct = float(value)
    if not 0.0 <= pct <= 100.0:
        raise argparse.ArgumentTypeError("breadth must be between 0 and 100")
    return pct


def _load_real_etfs(args, yahoo: YahooPositionProvider):
    """Return (tqqq, sqqq, source_label) from CSV files, Polygon/Massive, or Yahoo."""
    if args.tqqq_csv or args.sqqq_csv:
        if not (args.tqqq_csv and args.sqqq_csv):
            raise RuntimeError("Provide both --tqqq-csv and --sqqq-csv")
        return load_ohlcv_csv(Path(args.tqqq_csv)), load_ohlcv_csv(Path(args.sqqq_csv)), "csv"
    if args.etf_source == "polygon":
        polygon = PolygonPositionProvider()
        if not polygon.has_key:
            raise RuntimeError(
                "No Polygon/Massive API key found. Set POLYGON_API_KEY (or MASSIVE_API_KEY) in the "
                "environment or a .env file, or pass --tqqq-csv/--sqqq-csv with downloaded files."
            )
        return polygon.fetch("TQQQ", start="2010-01-01"), polygon.fetch("SQQQ", start="2010-01-01"), "polygon"
    return yahoo.fetch("TQQQ", period="max"), yahoo.fetch("SQQQ", period="max"), "yahoo"


def _etf_span(df) -> dict:
    closes = df["Close"].dropna()
    return {"first": str(closes.index[0].date()), "last": str(closes.index[-1].date()), "bars": int(len(closes))}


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
    run_backtest = args.backtest or args.real_etfs
    paper_path = Path(args.paper_account) if args.paper_account else _ROOT / default_account_path()

    cfg = PositionTradingConfig()
    provider = YahooPositionProvider()
    ndx = provider.fetch("^NDX", period="max")

    vix_df = None
    vix_error = None
    try:
        vix_df = provider.fetch("^VIX", period="max")
    except Exception as exc:
        vix_error = str(exc)

    ndx_date = ndx["Close"].dropna().index[-1]
    vix_now = latest_aligned_value(vix_df, ndx_date)
    allocation = evaluate_position(ndx, cfg, vix=vix_now, breadth_pct=args.breadth_pct)

    exec_cfg = ExecutionConfig(
        mode=args.mode,
        live_confirm=args.live_confirm,
        kill_switch=args.kill_switch_on or args.mode != "live",
    )
    allowed, reason = validate_execution_config(exec_cfg)

    result = {
        "rules_version": "2.0",
        "parameter_hash": cfg.parameter_hash(),
        "execution": {"mode": args.mode, "allowed": allowed, "reason": reason},
        "allocation": allocation.to_dict(),
        "latest_ndx_close": float(ndx["Close"].dropna().iloc[-1]),
        "inputs": {
            "vix": vix_now,
            "vix_error": vix_error,
            "breadth_pct": args.breadth_pct,
            "provider_warnings": provider.last_warnings,
        },
        "paper_share_deltas": [],
    }

    if args.mode in ("dry_run", "paper"):
        prices = {}
        for symbol in ("TQQQ", "SQQQ"):
            try:
                hist = provider.fetch(symbol, period="5d")
                prices[symbol] = float(hist["Close"].dropna().iloc[-1])
            except Exception as exc:
                result["execution"][f"{symbol}_price_error"] = str(exc)
        if all(prices.get(s, 0.0) > 0 for s in ("TQQQ", "SQQQ")):
            ledger = load_account(paper_path)
            if ledger is not None:
                value = account_nav(ledger, prices)
                held = {s: int(ledger["shares"][s]) for s in ("TQQQ", "SQQQ")}
                result["inputs"]["share_deltas_basis"] = f"paper account NAV {value:,.0f} and its shares"
            else:
                value, held = args.account, {"TQQQ": 0, "SQQQ": 0}
                result["inputs"]["share_deltas_basis"] = "no paper account: assumes zero holdings"
            deltas = reconcile_allocation(value, prices, allocation, held)
            result["paper_share_deltas"] = [
                {"symbol": d.symbol, "target": d.target_shares, "delta": d.delta_shares}
                for d in deltas
            ]

    if args.paper_step:
        try:
            frames = {s: provider.fetch(s, period="max") for s in ("TQQQ", "SQQQ")}
            step_prices = prices_on_date(ndx_date, frames)
            ledger = None if args.paper_reset else load_account(paper_path)
            if ledger is None:
                ledger = new_account(args.paper_cash)
            ledger, step_allocation, applied = step_account(
                ledger, ndx, step_prices, cfg, vix=vix_now, breadth_pct=args.breadth_pct
            )
            if applied or args.paper_reset or not paper_path.exists():
                save_account(ledger, paper_path)
        except PaperAccountError as exc:
            print(f"Paper step refused: {exc}", file=sys.stderr)
            return 2
        result["paper_account"] = {
            "path": str(paper_path),
            "applied": applied,
            "summary": account_summary(ledger),
            "last_step": ledger["history"][-1] if ledger["history"] else None,
        }

    if run_backtest:
        def _summary(bt) -> dict:
            return {
                "parameter_hash": bt.parameter_hash,
                "start": bt.start_date,
                "end": bt.end_date,
                "final_equity": bt.final_equity,
                "cagr": bt.cagr,
                "volatility": bt.volatility,
                "sharpe": bt.sharpe,
                "max_drawdown": bt.max_drawdown,
                "max_drawdown_duration_days": bt.max_drawdown_duration,
                "rebalances": bt.num_rebalances,
                "trades_per_week": bt.trades_per_week,
                "turnover": bt.turnover,
                "benchmark_ndx_cagr": bt.benchmark_cagr,
                "benchmark_ndx_max_drawdown": bt.benchmark_max_drawdown,
                "tqqq_buy_hold_max_drawdown": bt.tqqq_buy_hold_max_drawdown,
                "real_etf_days": bt.real_etf_days,
                "proxy_fallback_days": bt.proxy_fallback_days,
                "annual_returns": bt.annual_returns,
                "state_days": bt.state_days,
                "overlay_days": bt.overlay_days,
                "assumptions": bt.assumptions,
            }

        if args.real_etfs:
            try:
                tqqq_df, sqqq_df, etf_source = _load_real_etfs(args, provider)
                real = run_position_backtest(
                    ndx, tqqq=tqqq_df, sqqq=sqqq_df, cfg=cfg, vix=vix_df,
                    initial_capital=args.account, require_real_etfs=True,
                )
            except Exception as exc:
                print(f"Real-ETF backtest failed: {exc}", file=sys.stderr)
                return 2
            proxy_same_window = run_position_backtest(
                ndx, cfg=cfg, vix=vix_df, initial_capital=args.account, start_date=real.start_date,
            )
            result["backtest"] = _summary(real)
            result["backtest"]["data_source"] = etf_source
            result["analytics"] = build_analytics(real.equity_curve)
            result["backtest_proxy_same_window"] = _summary(proxy_same_window)
            result["real_data_validation"] = {
                "etf_source": etf_source,
                "tqqq_data": _etf_span(tqqq_df),
                "sqqq_data": _etf_span(sqqq_df),
                "tqqq_vs_3x_proxy": compare_proxy_to_real(ndx, tqqq_df, 3.0),
                "sqqq_vs_minus3x_proxy": compare_proxy_to_real(ndx, sqqq_df, -3.0),
            }
            result["inputs"]["provider_warnings"] = provider.last_warnings
        else:
            plain = run_position_backtest(ndx, cfg=cfg, vix=vix_df, initial_capital=args.account)
            result["backtest"] = _summary(plain)
            result["analytics"] = build_analytics(plain.equity_curve)

    print(json.dumps(result, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
