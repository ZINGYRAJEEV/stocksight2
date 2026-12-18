"""Command and in-app runners for the NDX position-trading screener."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional


def _validate_options(
    *,
    backtest: bool,
    real_etfs: bool,
    paper_step: bool,
    etf_source: str,
    breadth_pct: Optional[float],
) -> Optional[float]:
    if paper_step and (backtest or real_etfs):
        raise ValueError("paper_step cannot be combined with a backtest")
    if etf_source not in ("yahoo", "polygon"):
        raise ValueError("etf_source must be 'yahoo' or 'polygon'")
    if breadth_pct is None:
        return None
    value = float(breadth_pct)
    if not 0.0 <= value <= 100.0:
        raise ValueError("breadth_pct must be between 0 and 100")
    return value


def _build_cli_command(
    *,
    backtest: bool = False,
    real_etfs: bool = False,
    paper_step: bool = False,
    etf_source: str = "yahoo",
    breadth_pct: Optional[float] = None,
) -> tuple[Path, list[str]]:
    validated_breadth = _validate_options(
        backtest=backtest,
        real_etfs=real_etfs,
        paper_step=paper_step,
        etf_source=etf_source,
        breadth_pct=breadth_pct,
    )
    repo_root = Path(__file__).resolve().parents[1]
    script = repo_root / "scripts" / "run_position_trading.py"
    command = [sys.executable, str(script), "--once", "--mode", "dry_run"]
    if paper_step:
        command += ["--paper-step"]
    elif real_etfs:
        command = [sys.executable, str(script), "--once", "--real-etfs", "--mode", "dry_run"]
        if etf_source != "yahoo":
            command += ["--etf-source", etf_source]
    elif backtest:
        command = [sys.executable, str(script), "--once", "--backtest", "--mode", "dry_run"]
    if validated_breadth is not None:
        command += ["--breadth-pct", f"{validated_breadth:g}"]
    return repo_root, command


def _backtest_summary(bt: Any) -> dict[str, Any]:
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


def _etf_span(df: Any) -> dict[str, Any]:
    closes = df["Close"].dropna()
    return {"first": str(closes.index[0].date()), "last": str(closes.index[-1].date()), "bars": int(len(closes))}


def _load_real_etfs(
    *,
    etf_source: str,
    yahoo: Any,
    tqqq_csv: Optional[str] = None,
    sqqq_csv: Optional[str] = None,
):
    from position_trading_provider import PolygonPositionProvider, load_ohlcv_csv

    if tqqq_csv or sqqq_csv:
        if not (tqqq_csv and sqqq_csv):
            raise RuntimeError("Provide both --tqqq-csv and --sqqq-csv")
        return load_ohlcv_csv(Path(tqqq_csv)), load_ohlcv_csv(Path(sqqq_csv)), "csv"
    if etf_source == "polygon":
        polygon = PolygonPositionProvider()
        if not polygon.has_key:
            raise RuntimeError(
                "No Polygon/Massive API key found. Set POLYGON_API_KEY (or MASSIVE_API_KEY) in the "
                "environment or a .env file, or pass --tqqq-csv/--sqqq-csv with downloaded files."
            )
        return polygon.fetch("TQQQ", start="2010-01-01"), polygon.fetch("SQQQ", start="2010-01-01"), "polygon"
    return yahoo.fetch("TQQQ", period="max"), yahoo.fetch("SQQQ", period="max"), "yahoo"


def run_position_in_app(
    *,
    backtest: bool = False,
    real_etfs: bool = False,
    paper_step: bool = False,
    etf_source: str = "yahoo",
    breadth_pct: Optional[float] = None,
    account_value: float = 100_000.0,
    mode: str = "dry_run",
    live_confirm: str = "",
    kill_switch_on: bool = False,
    ndx: Any = None,
    vix_df: Any = None,
    vix_error: Optional[str] = None,
    provider: Any = None,
    paper_account_path: Optional[Path] = None,
    paper_reset: bool = False,
    paper_cash: float = 100_000.0,
    tqqq_csv: Optional[str] = None,
    sqqq_csv: Optional[str] = None,
) -> dict[str, Any]:
    """Run the NDX position-trading workflow directly in-process (shared by UI and CLI)."""
    from position_trading_analytics import build_analytics
    from position_trading_execution import ExecutionConfig, reconcile_allocation, validate_execution_config
    from position_trading_paper import (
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
    from position_trading_provider import YahooPositionProvider
    from position_trading_strategy import (
        PositionTradingConfig,
        compare_proxy_to_real,
        evaluate_position,
        latest_aligned_value,
        run_position_backtest,
    )

    repo_root, command = _build_cli_command(
        backtest=backtest,
        real_etfs=real_etfs,
        paper_step=paper_step,
        etf_source=etf_source,
        breadth_pct=breadth_pct,
    )
    validated_breadth = _validate_options(
        backtest=backtest,
        real_etfs=real_etfs,
        paper_step=paper_step,
        etf_source=etf_source,
        breadth_pct=breadth_pct,
    )
    run_backtest = backtest or real_etfs
    paper_path = Path(paper_account_path) if paper_account_path else repo_root / default_account_path()

    cfg = PositionTradingConfig()
    provider = provider or YahooPositionProvider(repo_root / "output" / "position_trading_cache")
    if ndx is None:
        ndx = provider.fetch("^NDX", period="max")
    if vix_df is None and vix_error is None:
        try:
            vix_df = provider.fetch("^VIX", period="max")
        except Exception as exc:
            vix_error = str(exc)

    ndx_date = ndx["Close"].dropna().index[-1]
    vix_now = latest_aligned_value(vix_df, ndx_date)
    allocation = evaluate_position(ndx, cfg, vix=vix_now, breadth_pct=validated_breadth)

    exec_cfg = ExecutionConfig(
        mode=mode,
        live_confirm=live_confirm,
        kill_switch=kill_switch_on or mode != "live",
    )
    allowed, reason = validate_execution_config(exec_cfg)

    payload: dict[str, Any] = {
        "rules_version": "2.0",
        "parameter_hash": cfg.parameter_hash(),
        "execution": {"mode": mode, "allowed": allowed, "reason": reason},
        "allocation": allocation.to_dict(),
        "latest_ndx_close": float(ndx["Close"].dropna().iloc[-1]),
        "inputs": {
            "vix": vix_now,
            "vix_error": vix_error,
            "breadth_pct": validated_breadth,
            "provider_warnings": list(getattr(provider, "last_warnings", [])),
        },
        "paper_share_deltas": [],
    }

    if mode in ("dry_run", "paper"):
        prices: dict[str, float] = {}
        for symbol in ("TQQQ", "SQQQ"):
            try:
                hist = provider.fetch(symbol, period="5d")
                prices[symbol] = float(hist["Close"].dropna().iloc[-1])
            except Exception as exc:
                payload["execution"][f"{symbol}_price_error"] = str(exc)
        if all(prices.get(s, 0.0) > 0 for s in ("TQQQ", "SQQQ")):
            ledger = load_account(paper_path)
            if ledger is not None:
                value = account_nav(ledger, prices)
                held = {s: int(ledger["shares"][s]) for s in ("TQQQ", "SQQQ")}
                payload["inputs"]["share_deltas_basis"] = f"paper account NAV {value:,.0f} and its shares"
            else:
                value, held = float(account_value), {"TQQQ": 0, "SQQQ": 0}
                payload["inputs"]["share_deltas_basis"] = f"no paper account: assumes ${value:,.0f} and zero holdings"
            deltas = reconcile_allocation(value, prices, allocation, held)
            payload["paper_share_deltas"] = [
                {"symbol": d.symbol, "target": d.target_shares, "delta": d.delta_shares}
                for d in deltas
            ]

    if paper_step:
        try:
            frames = {s: provider.fetch(s, period="max") for s in ("TQQQ", "SQQQ")}
            step_prices = prices_on_date(ndx_date, frames)
            ledger = None if paper_reset else load_account(paper_path)
            if ledger is None:
                ledger = new_account(paper_cash)
            ledger, _step_allocation, applied = step_account(
                ledger, ndx, step_prices, cfg, vix=vix_now, breadth_pct=validated_breadth
            )
            if applied or paper_reset or not paper_path.exists():
                save_account(ledger, paper_path)
        except PaperAccountError as exc:
            return {
                "ok": False,
                "runner": "in_app",
                "command": command,
                "returncode": 2,
                "stdout": "",
                "stderr": f"Paper step refused: {exc}",
            }
        payload["paper_account"] = {
            "path": str(paper_path),
            "applied": applied,
            "summary": account_summary(ledger),
            "last_step": ledger["history"][-1] if ledger["history"] else None,
        }

    if run_backtest:
        if real_etfs:
            try:
                tqqq_df, sqqq_df, resolved_source = _load_real_etfs(
                    etf_source=etf_source,
                    yahoo=provider,
                    tqqq_csv=tqqq_csv,
                    sqqq_csv=sqqq_csv,
                )
                real = run_position_backtest(
                    ndx, tqqq=tqqq_df, sqqq=sqqq_df, cfg=cfg, vix=vix_df,
                    initial_capital=float(account_value), require_real_etfs=True,
                )
            except Exception as exc:
                return {
                    "ok": False,
                    "runner": "in_app",
                    "command": command,
                    "returncode": 2,
                    "stdout": "",
                    "stderr": f"Real-ETF backtest failed: {exc}",
                }
            proxy_same_window = run_position_backtest(
                ndx, cfg=cfg, vix=vix_df, initial_capital=float(account_value), start_date=real.start_date,
            )
            payload["backtest"] = _backtest_summary(real)
            payload["backtest"]["data_source"] = resolved_source
            payload["analytics"] = build_analytics(real.equity_curve)
            payload["backtest_proxy_same_window"] = _backtest_summary(proxy_same_window)
            payload["real_data_validation"] = {
                "etf_source": resolved_source,
                "tqqq_data": _etf_span(tqqq_df),
                "sqqq_data": _etf_span(sqqq_df),
                "tqqq_vs_3x_proxy": compare_proxy_to_real(ndx, tqqq_df, 3.0),
                "sqqq_vs_minus3x_proxy": compare_proxy_to_real(ndx, sqqq_df, -3.0),
            }
            payload["inputs"]["provider_warnings"] = list(getattr(provider, "last_warnings", []))
        else:
            plain = run_position_backtest(
                ndx, cfg=cfg, vix=vix_df, initial_capital=float(account_value),
            )
            payload["backtest"] = _backtest_summary(plain)
            payload["analytics"] = build_analytics(plain.equity_curve)

    return {
        "ok": True,
        "runner": "in_app",
        "command": command,
        "returncode": 0,
        "payload": payload,
        "stderr": "",
    }


def run_position_command(
    *,
    backtest: bool = False,
    real_etfs: bool = False,
    paper_step: bool = False,
    etf_source: str = "yahoo",
    breadth_pct: Optional[float] = None,
    timeout_sec: int = 300,
) -> dict[str, Any]:
    """Run one approved dry-run position-trading command without shell access."""
    repo_root, command = _build_cli_command(
        backtest=backtest,
        real_etfs=real_etfs,
        paper_step=paper_step,
        etf_source=etf_source,
        breadth_pct=breadth_pct,
    )
    if real_etfs:
        timeout_sec = max(timeout_sec, 600)

    try:
        completed = subprocess.run(
            command,
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        return {
            "ok": False,
            "runner": "cli",
            "command": command,
            "returncode": None,
            "stdout": "",
            "stderr": f"Command timed out after {timeout_sec} seconds: {exc}",
        }
    except OSError as exc:
        return {
            "ok": False,
            "runner": "cli",
            "command": command,
            "returncode": None,
            "stdout": "",
            "stderr": f"Could not start position-trading command: {exc}",
        }
    if completed.returncode != 0:
        return {
            "ok": False,
            "runner": "cli",
            "command": command,
            "returncode": completed.returncode,
            "stdout": completed.stdout,
            "stderr": completed.stderr or "Position-trading command failed.",
        }

    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        return {
            "ok": False,
            "runner": "cli",
            "command": command,
            "returncode": completed.returncode,
            "stdout": completed.stdout,
            "stderr": f"Invalid JSON output: {exc}",
        }
    return {
        "ok": True,
        "runner": "cli",
        "command": command,
        "returncode": completed.returncode,
        "payload": payload,
        "stderr": "",
    }
