"""NDX v3 validation harness — implements SPEC.md §2, §5–§7 exactly. Usage: python v3_harness.py <repo_root>

Fixes from the 2026-12-18 agent reviews:
  * data-quality-auditor: drop today's bar if the US session is not closed (partial intraday bar);
    real ETFs use dividend-adjusted closes (total return); benchmark includes dividends.
  * quant-validator: one Sharpe definition everywhere (excess over T-bill); cash earns T-bills.
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import yfinance as yf

ROOT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd()
sys.path.insert(0, str(ROOT / "stocksight"))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
from position_trading_provider import YahooPositionProvider  # noqa: E402
from position_trading_v3 import V3Config, held_tiers, tier_weights  # noqa: E402

ER = {"QQQ": 0.0020, "QLD": 0.0095, "TQQQ": 0.0095}
BASE_COST, SMALL_COST, CFD_CARRY = 0.0015, 0.0015 + 1.0 / 388.0, 0.03
REAL_START, RECENT_START = "2010-03-01", "2022-01-01"
SYMS = ("QQQ", "QLD", "TQQQ")


def _drop_partial(df: pd.DataFrame) -> pd.DataFrame:
    now = datetime.now(ZoneInfo("America/New_York"))
    if len(df) and df.index[-1].date() == now.date() and (now.hour, now.minute) < (16, 15):
        return df.iloc[:-1]
    return df


def load():
    prov = YahooPositionProvider(ROOT / "output" / "position_trading_cache")
    ndx = _drop_partial(prov.fetch("^NDX", period="max"))
    irx = prov.fetch("^IRX", period="max")
    idx = ndx.index
    c = ndx["Close"].astype(float)
    r = c.pct_change().fillna(0.0)
    irx_c = irx["Close"].astype(float)
    irx_c.index = pd.to_datetime(irx_c.index).normalize()
    rf = (irx_c.reindex(pd.DatetimeIndex(idx).normalize(), method="ffill", tolerance=pd.Timedelta(days=5))
          .fillna(0.0).to_numpy() / 100.0) / 252.0
    rf = pd.Series(rf, index=idx)
    proxy = {"QQQ": r - ER["QQQ"] / 252,
             "QLD": 2 * r - rf - ER["QLD"] / 252,
             "TQQQ": 3 * r - 2 * rf - ER["TQQQ"] / 252}
    real = {}
    for s in SYMS:  # total return (dividends reinvested), splits adjusted
        h = yf.Ticker(s).history(period="max", auto_adjust=True)
        h.index = pd.to_datetime(h.index).tz_localize(None).normalize()
        real[s] = h["Close"].reindex(pd.DatetimeIndex(idx).normalize()).pct_change().set_axis(idx)
    bench_proxy = r + 0.01 / 252
    return c, rf, proxy, real, bench_proxy


def simulate(w, rets, rf, *, delay=0, cost=BASE_COST, carry=0.0, start=None):
    held = w.reindex(columns=list(SYMS), fill_value=0.0).shift(delay + 1).fillna(0.0)
    turn = held.diff().abs().sum(axis=1).fillna(0.0)
    cash = (1 - held.sum(axis=1)).clip(lower=0)
    R = sum(held[s] * rets[s] for s in SYMS) + cash * rf - turn * cost
    if carry:
        R = R - (held["QLD"] + held["TQQQ"]) * carry / 252
    first = w.index[0]
    R = R.loc[max(first, pd.Timestamp(start)) if start else first:].dropna()
    return stats(R, rf, turn.loc[R.index])


def stats(R, rf, turn=None):
    eq = (1 + R).cumprod()
    yrs = len(R) / 252
    switches = (turn > 1e-9) if turn is not None else pd.Series(False, index=R.index)
    return {
        "cagr": eq.iloc[-1] ** (1 / yrs) - 1, "dd": (eq / eq.cummax() - 1).min(),
        "sharpe": (R - rf.reindex(R.index)).mean() / R.std() * np.sqrt(252),
        "worst_day": R.min(), "worst_21d": ((1 + R).rolling(21).apply(np.prod, raw=True) - 1).min(),
        "sw_yr": switches.sum() / yrs, "sw_max": int(switches.groupby(R.index.year).sum().max()),
        "yearly": (1 + R).groupby(R.index.year).prod() - 1, "start": R.index[0].date(), "end": R.index[-1].date(),
    }


def weights_for(c, cfg):
    rec = held_tiers(c, cfg)
    first_valid = rec["SMA"].first_valid_index()
    return tier_weights(rec["held"]).loc[first_valid:], rec


def run_all(c, rf, proxy, real, cfg, delay=0, cost=BASE_COST, carry=0.0):
    w, rec = weights_for(c, cfg)
    return {"proxy": simulate(w, proxy, rf, delay=delay, cost=cost, carry=carry),
            "real": simulate(w, real, rf, delay=delay, cost=cost, carry=carry, start=REAL_START),
            "recent": simulate(w, real, rf, delay=delay, cost=cost, carry=carry, start=RECENT_START)}, rec


def lookahead_ok(c, cfg, samples=25):
    full = held_tiers(c, cfg)["held"]
    pts = np.linspace(400, len(c) - 1, samples).astype(int)
    return all(held_tiers(c.iloc[: p + 1], cfg)["held"].iloc[-1] == full.iloc[p] for p in pts)


def f(m):
    return f"{m['cagr']:.1%} / {m['dd']:.0%} / {m['sharpe']:.2f}"


def main():
    c, rf, proxy, real, bench_proxy = load()
    print(f"NDX {c.index[0].date()} → {c.index[-1].date()} (partial bar dropped if session open)\n")
    first = held_tiers(c, V3Config())["SMA"].first_valid_index()
    bw = pd.DataFrame({"QQQ": 1.0, "QLD": 0.0, "TQQQ": 0.0}, index=c.loc[first:].index)
    B = {"proxy": simulate(bw, {"QQQ": bench_proxy, "QLD": proxy["QLD"], "TQQQ": proxy["TQQQ"]}, rf, cost=0),
         "real": simulate(bw, real, rf, cost=0, start=REAL_START),
         "recent": simulate(bw, real, rf, cost=0, start=RECENT_START)}

    rows = [("Benchmark (NDX+1% div / QQQ TR)", B, None)]
    results = {}
    for cand in ("A", "B", "C"):
        for d in (0, 1):
            res, rec = run_all(c, rf, proxy, real, V3Config(candidate=cand), delay=d)
            results[(cand, d)] = (res, rec)
            rows.append((f"{cand} · delay {d}", res, rec))
    # Rule D reference (TQQQ > 250d)
    sma = c.rolling(250).mean()
    wD = pd.DataFrame({"QQQ": 0.0, "QLD": 0.0, "TQQQ": (c > sma).astype(float)}, index=c.index).loc[first:]
    D = {"proxy": simulate(wD, proxy, rf), "real": simulate(wD, real, rf, start=REAL_START),
         "recent": simulate(wD, real, rf, start=RECENT_START)}
    rows.append(("D ref: TQQQ>250d · delay 0", D, None))

    print("CAGR / max DD / excess Sharpe\n")
    print("| Model | Proxy 1986– | Real 2010– (TR) | Real 2022– | Worst day / 21d (proxy) | Switches/yr (max yr) |")
    print("|---|---|---|---|---|---|")
    for name, m, _ in rows:
        print(f"| {name} | {f(m['proxy'])} | {f(m['real'])} | {f(m['recent'])} | "
              f"{m['proxy']['worst_day']:.0%} / {m['proxy']['worst_21d']:.0%} | "
              f"{m['proxy']['sw_yr']:.1f} ({m['proxy']['sw_max']}) |")

    # ── Gates for A (SPEC §7) ──
    A, recA = results[("A", 0)]
    A1, _ = results[("A", 1)]
    Cc, _ = results[("C", 0)]
    small, _ = run_all(c, rf, proxy, real, V3Config(), cost=SMALL_COST)
    cfd, _ = run_all(c, rf, proxy, real, V3Config(), cost=SMALL_COST, carry=CFD_CARRY)
    stab = {}
    for k, vals in (("trend_window", (200, 300)), ("vol_window", (16, 24)), ("sigma_target", (0.20, 0.30))):
        for v in vals:
            stab[f"{k}={v}"] = run_all(c, rf, proxy, real, V3Config(**{k: v}))[0]
    stab_ok = all(abs(s["proxy"]["sharpe"] - A["proxy"]["sharpe"]) <= 0.15 and
                  abs(s["real"]["sharpe"] - A["real"]["sharpe"]) <= 0.15 and
                  s["real"]["sharpe"] > B["real"]["sharpe"] and s["real"]["dd"] > -0.50 for s in stab.values())
    gates = [
        ("1 Excess Sharpe proxy > benchmark", A["proxy"]["sharpe"] > B["proxy"]["sharpe"],
         f"{A['proxy']['sharpe']:.2f} vs {B['proxy']['sharpe']:.2f}"),
        ("2 Excess Sharpe real > QQQ TR", A["real"]["sharpe"] > B["real"]["sharpe"],
         f"{A['real']['sharpe']:.2f} vs {B['real']['sharpe']:.2f}"),
        ("3 Max DD real > −50%", A["real"]["dd"] > -0.50, f"{A['real']['dd']:.1%}"),
        ("4 Max DD proxy > benchmark (target −60%)", A["proxy"]["dd"] > B["proxy"]["dd"],
         f"{A['proxy']['dd']:.1%} vs {B['proxy']['dd']:.1%}"),
        ("5 CAGR real 2022– > 0", A["recent"]["cagr"] > 0, f"{A['recent']['cagr']:.1%}"),
        ("6 ±20% parameter stability", stab_ok, "; ".join(
            f"{k}: {s['proxy']['sharpe']:.2f}/{s['real']['sharpe']:.2f}/{s['real']['dd']:.0%}" for k, s in stab.items())),
        ("7 Delay 1 ≥ benchmark − 0.05", A1["proxy"]["sharpe"] >= B["proxy"]["sharpe"] - 0.05 and
         A1["real"]["sharpe"] >= B["real"]["sharpe"] - 0.05,
         f"proxy {A1['proxy']['sharpe']:.2f}, real {A1['real']['sharpe']:.2f}"),
        ("8 Turnover ≤ 15/yr avg, ≤ 25 any year",
         max(A["proxy"]["sw_yr"], A["real"]["sw_yr"]) <= 15 and max(A["proxy"]["sw_max"], A["real"]["sw_max"]) <= 25,
         f"{A['proxy']['sw_yr']:.1f}/yr proxy, {A['real']['sw_yr']:.1f}/yr real, max year {max(A['proxy']['sw_max'], A['real']['sw_max'])}"),
        ("9 Small-account costs: gate 2 holds", small["real"]["sharpe"] > B["real"]["sharpe"],
         f"{small['real']['sharpe']:.2f} (CFD stress {cfd['real']['sharpe']:.2f}, CAGR {cfd['real']['cagr']:.1%})"),
        ("10 A real Sharpe ≥ C", A["real"]["sharpe"] >= Cc["real"]["sharpe"],
         f"{A['real']['sharpe']:.2f} vs {Cc['real']['sharpe']:.2f}"),
        ("11 No lookahead", lookahead_ok(c, V3Config()), "truncation-invariant held tier on 25 dates"),
    ]
    print("\n## Gates — Candidate A (decides verdict)\n| Gate | Result | Evidence |\n|---|---|---|")
    for g, ok, ev in gates:
        print(f"| {g} | {'✅' if ok else '❌'} | {ev} |")
    print(f"\nVERDICT A: {'PASS' if all(ok for _, ok, _ in gates) else 'FAIL'} "
          f"({sum(ok for _, ok, _ in gates)}/11 gates)")

    held = recA["held"].loc[first:]
    print("\nTime in tier (A, proxy window):", {v: f"{(held == k).mean():.0%}" for k, v in
                                               {0: 'cash', 1: 'QQQ', 2: 'QLD', 3: 'TQQQ'}.items()})
    yrs = [1987, 2000, 2001, 2002, 2008, 2018, 2020, 2022, 2023, 2024, 2025, 2026]
    print("\n| Year | " + " | ".join(map(str, yrs)) + " |\n|---|" + "---|" * len(yrs))
    for name, m in (("Benchmark", B), ("A d0", A), ("C d0", Cc), ("D ref", D)):
        y = m["proxy"]["yearly"]
        print(f"| {name} | " + " | ".join(f"{y.get(x, float('nan')):+.0%}" for x in yrs) + " |")


if __name__ == "__main__":
    main()
