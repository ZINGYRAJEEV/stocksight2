#!/usr/bin/env python3
"""Robustness checks for the NDX position-trading engine (or a config variant of it).

Runs, on cached ^NDX / ^VIX data:
  1. lookahead   - indicators and backtest equity must not change when future bars are removed
  2. baseline    - the configured rules, proxy or real ETFs
  3. sensitivity - every numeric PositionTradingConfig field nudged by +/- --step (default 20%)
  4. costs       - 1x / 2x / 3x trading cost
  5. delay       - execution_delay_bars 0 / 1 / 2
  6. subperiods  - backtest restarted at several start dates

Usage (from repo root):
  .venv/Scripts/python.exe .claude/skills/validate-strategy/scripts/position_robustness.py
  ... --override vix_threshold=30 --override weak_bull_target=0.4   # validate a variant
  ... --real-etfs --checks baseline,costs                              # actual TQQQ/SQQQ
  ... --json output/validation/run.json

Prints a markdown report. Exit code 1 if the lookahead check fails.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import fields, replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "stocksight"))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from position_trading_provider import YahooPositionProvider  # noqa: E402
from position_trading_strategy import (  # noqa: E402
    PositionTradingConfig,
    compute_indicators,
    run_position_backtest,
)

ALL_CHECKS = ("lookahead", "baseline", "sensitivity", "costs", "delay", "subperiods")


def _parse_override(cfg: PositionTradingConfig, items: list[str]) -> PositionTradingConfig:
    types = {f.name: f.type for f in fields(cfg)}
    changes = {}
    for item in items:
        key, _, raw = item.partition("=")
        if key not in types:
            raise SystemExit(f"Unknown config field '{key}'. Valid: {', '.join(types)}")
        changes[key] = int(raw) if isinstance(getattr(cfg, key), int) else float(raw)
    return replace(cfg, **changes)


def _row(label: str, r) -> dict:
    return {
        "variant": label,
        "cagr": r.cagr,
        "max_dd": r.max_drawdown,
        "sharpe": r.sharpe,
        "vol": r.volatility,
        "trades_wk": r.trades_per_week,
        "final": r.final_equity,
        "start": r.start_date,
        "end": r.end_date,
    }


def _table(rows: list[dict]) -> str:
    out = ["| Variant | CAGR | Max DD | Sharpe | Vol | Trades/wk | Window |", "|---|---:|---:|---:|---:|---:|---|"]
    for r in rows:
        if "error" in r:
            out.append(f"| {r['variant']} | error: {r['error']} | | | | | |")
            continue
        sharpe = "–" if np.isnan(r["sharpe"]) else f"{r['sharpe']:.2f}"
        vol = "–" if np.isnan(r["vol"]) else f"{r['vol']:.1%}"
        out.append(
            f"| {r['variant']} | {r['cagr']:.1%} | {r['max_dd']:.1%} | {sharpe} | {vol} | "
            f"{r['trades_wk']:.2f} | {r['start']} → {r['end']} |"
        )
    return "\n".join(out)


def check_lookahead(ndx: pd.DataFrame, vix, cfg: PositionTradingConfig, samples: int) -> dict:
    full = compute_indicators(ndx, cfg)
    valid = full.dropna().index
    if len(valid) < samples + 10:
        return {"ok": False, "detail": "not enough history"}
    picks = valid[np.linspace(len(valid) // 4, len(valid) - 2, samples).astype(int)]
    cols = [c for c in full.columns if c in ("SMA_REGIME", "SMA_TREND", "ROC", "ATR_PCT")]
    mismatches = []
    for d in picks:
        part = compute_indicators(ndx.loc[:d], cfg).iloc[-1]
        for c in cols:
            a, b = float(full.at[d, c]), float(part[c])
            if not np.isclose(a, b, rtol=1e-9, atol=1e-12):
                mismatches.append(f"indicator {c} @ {d.date()}: full={a:.6g} truncated={b:.6g}")

    # Backtest equity up to a cut date must not depend on bars after it.
    cut = valid[int(len(valid) * 0.75)]
    eq_full = run_position_backtest(ndx, cfg=cfg, vix=vix).equity_curve["Equity"]
    eq_cut = run_position_backtest(ndx.loc[:cut], cfg=cfg, vix=vix).equity_curve["Equity"]
    common = eq_cut.index[:-2]
    diff = (eq_full.reindex(common) - eq_cut.reindex(common)).abs().max()
    if not np.isfinite(diff) or diff > 1e-6 * float(eq_cut.iloc[0]):
        mismatches.append(f"backtest equity diverges before {cut.date()} (max abs diff {diff:.4g})")
    return {"ok": not mismatches, "samples": int(samples), "mismatches": mismatches[:20]}


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--checks", default=",".join(ALL_CHECKS), help=f"comma list from {ALL_CHECKS}")
    ap.add_argument("--override", action="append", default=[], help="field=value on PositionTradingConfig")
    ap.add_argument("--step", type=float, default=0.20, help="relative nudge for sensitivity (0.2 = ±20%%)")
    ap.add_argument("--params", default="", help="comma list of config fields to perturb (default: all)")
    ap.add_argument("--real-etfs", action="store_true", help="use actual TQQQ/SQQQ (Yahoo) instead of ±3x proxy")
    ap.add_argument("--refresh", action="store_true", help="force re-download of cached data")
    ap.add_argument("--lookahead-samples", type=int, default=25)
    ap.add_argument("--json", default="", help="also write full results to this JSON path")
    args = ap.parse_args()

    checks = [c.strip() for c in args.checks.split(",") if c.strip()]
    cfg = _parse_override(PositionTradingConfig(), args.override)
    provider = YahooPositionProvider(ROOT / "output" / "position_trading_cache")
    ndx = provider.fetch("^NDX", period="max", force=args.refresh)
    try:
        vix = provider.fetch("^VIX", period="max", force=args.refresh)
    except Exception as exc:  # VIX is an overlay input, not required
        print(f"> VIX unavailable ({exc}); VIX overlay off.")
        vix = None
    tqqq = sqqq = None
    if args.real_etfs:
        tqqq = provider.fetch("TQQQ", period="max", force=args.refresh)
        sqqq = provider.fetch("SQQQ", period="max", force=args.refresh)

    def bt(c: PositionTradingConfig = cfg, **kw):
        return run_position_backtest(ndx, tqqq=tqqq, sqqq=sqqq, cfg=c, vix=vix, require_real_etfs=args.real_etfs, **kw)

    report: dict = {
        "parameter_hash": cfg.parameter_hash(),
        "overrides": args.override,
        "data": "real TQQQ/SQQQ" if args.real_etfs else "±3x NDX proxy",
        "ndx_last_date": str(ndx.index[-1].date()),
    }
    print(f"# Robustness report · config `{cfg.parameter_hash()}` · {report['data']} · NDX through {report['ndx_last_date']}")
    if args.override:
        print(f"Overrides: {', '.join(args.override)}")

    failed = False
    if "lookahead" in checks:
        la = check_lookahead(ndx, vix, cfg, args.lookahead_samples)
        report["lookahead"] = la
        failed = not la["ok"]
        print("\n## 1. Lookahead (truncation invariance)")
        print("PASS: no value changed when future bars were removed." if la["ok"] else "**FAIL**")
        for m in la.get("mismatches", []):
            print(f"- {m}")

    base = bt()
    report["baseline"] = _row("baseline", base)
    if "baseline" in checks:
        print("\n## 2. Baseline")
        print(_table([report["baseline"], {**report["baseline"], "variant": "NDX buy & hold",
                                            "cagr": base.benchmark_cagr, "max_dd": base.benchmark_max_drawdown,
                                            "sharpe": float("nan"), "vol": float("nan"), "trades_wk": 0.0}]))
        print(f"\n3x buy & hold max DD: {base.tqqq_buy_hold_max_drawdown:.1%} · rebalances: {base.num_rebalances} · "
              f"turnover: {base.turnover:.1f}")
        if base.annual_returns:
            worst = sorted(base.annual_returns.items(), key=lambda kv: kv[1])[:3]
            print("Worst years: " + ", ".join(f"{y} {v:.1%}" for y, v in worst))

    if "sensitivity" in checks:
        wanted = {p.strip() for p in args.params.split(",") if p.strip()}
        rows = [report["baseline"]]
        for f in fields(cfg):
            if wanted and f.name not in wanted:
                continue
            value = getattr(cfg, f.name)
            for sign in (-1, 1):
                new = value * (1 + sign * args.step)
                new = max(1, int(round(new))) if isinstance(value, int) else float(new)
                if f.name.endswith(("_target", "_multiplier")) or "multiplier" in f.name:
                    new = min(new, 1.0)
                if new == value:
                    continue
                label = f"{f.name} {value}→{new:g}"
                try:
                    rows.append(_row(label, bt(replace(cfg, **{f.name: new}))))
                except Exception as exc:
                    rows.append({"variant": label, "error": str(exc)})
        ok_rows = [r for r in rows[1:] if "error" not in r]
        report["sensitivity"] = rows
        print(f"\n## 3. Parameter sensitivity (±{args.step:.0%})")
        print(_table(rows))
        if ok_rows:
            sh = [r["sharpe"] for r in ok_rows]
            dd = [r["max_dd"] for r in ok_rows]
            fragile = [r["variant"] for r in ok_rows
                       if r["sharpe"] < base.sharpe - 0.3 or r["max_dd"] < base.max_drawdown - 0.10]
            report["sensitivity_summary"] = {"sharpe_min": min(sh), "sharpe_max": max(sh),
                                             "max_dd_worst": min(dd), "fragile": fragile}
            print(f"\nSharpe range {min(sh):.2f}–{max(sh):.2f} (baseline {base.sharpe:.2f}); worst max DD {min(dd):.1%}.")
            print("Fragile (Sharpe −0.3 or DD 10pp worse): " + (", ".join(fragile) if fragile else "none"))

    if "costs" in checks:
        rows = []
        for mult in (1, 2, 3):
            rows.append(_row(f"cost x{mult} ({0.15 * mult:.2f}%/side)",
                             bt(commission_pct=0.001 * mult, slippage_pct=0.0005 * mult)))
        report["costs"] = rows
        print("\n## 4. Cost stress")
        print(_table(rows))

    if "delay" in checks:
        rows = [_row(f"delay {d} bar(s)", bt(execution_delay_bars=d)) for d in (0, 1, 2)]
        report["delay"] = rows
        print("\n## 5. Execution delay")
        print(_table(rows))

    if "subperiods" in checks:
        first = pd.Timestamp(base.start_date)
        last = ndx.index[-1]
        starts = [first] + [pd.Timestamp(y, 1, 1) for y in (2000, 2008, 2013, 2018, 2022) if first < pd.Timestamp(y, 1, 1) < last - pd.Timedelta(days=500)]
        rows = []
        for s in sorted(set(starts)):
            try:
                rows.append(_row(f"start {s.date()}", bt(start_date=str(s.date()))))
            except Exception as exc:
                rows.append({"variant": f"start {s.date()}", "error": str(exc)})
        report["subperiods"] = rows
        print("\n## 6. Start-date robustness")
        print(_table(rows))

    if args.json:
        out = Path(args.json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
        print(f"\nJSON written to {out}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
