"""Backtest the documented rules of the 'Multi-Strategy Systematic Position Trading Framework'
against the same NDX / TQQQ / SQQQ data as StockSight v2.0, with honest leveraged-ETF costs.

Only rules the document states precisely are modelled; the 7 sub-models are proprietary.
Signal on close k, held from close k+delay to the next close (delay 0 ≈ 15:50 trade on near-close data).
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(sys.argv[1])
sys.path.insert(0, str(ROOT / "stocksight"))
sys.stdout.reconfigure(encoding="utf-8")
from position_trading_provider import YahooPositionProvider  # noqa: E402
from position_trading_strategy import run_position_backtest  # noqa: E402

prov = YahooPositionProvider(ROOT / "output" / "position_trading_cache")
ndx = prov.fetch("^NDX", period="max")
irx = prov.fetch("^IRX", period="max")
tqqq = prov.fetch("TQQQ", period="max")
sqqq = prov.fetch("SQQQ", period="max")

c = ndx["Close"].astype(float)
idx = c.index
r = c.pct_change().fillna(0.0)
rf = (irx["Close"].reindex(idx, method="ffill").fillna(0.0) / 100.0) / 252.0  # daily T-bill
ER = 0.0095 / 252
# Honest 3x proxy: 3x index - 2x borrow (at T-bill) - expense ratio. Inverse: -3x + T-bill on collateral... - ER.
tq_proxy_naive = 3 * r
tq_proxy = 3 * r - 2 * rf - ER
sq_proxy = -3 * r + rf - ER  # approximate; real SQQQ shows small extra drag
tq_real = tqqq["Close"].astype(float).reindex(idx).pct_change()
sq_real = sqqq["Close"].astype(float).reindex(idx).pct_change()

print(f"NDX data: {idx[0].date()} → {idx[-1].date()} ({len(idx)} bars); ^IRX from {irx.index[0].date()}")
print(f"TQQQ/SQQQ real data from {tqqq.index[0].date()} / {sqqq.index[0].date()}\n")

# ── Proxy calibration vs real TQQQ (buy & hold over the overlap) ──
ov = tq_real.dropna().index[1:]
def cagr(x):
    eq = (1 + x).cumprod(); yrs = len(x) / 252
    return eq.iloc[-1] ** (1 / yrs) - 1
print("Proxy calibration, TQQQ buy&hold", ov[0].date(), "→", ov[-1].date())
print(f"  real TQQQ CAGR {cagr(tq_real.loc[ov]):.1%} | naive 3x proxy {cagr(tq_proxy_naive.loc[ov]):.1%} | "
      f"3x - financing - ER proxy {cagr(tq_proxy.loc[ov]):.1%}")
print(f"  real SQQQ CAGR {cagr(sq_real.loc[ov].dropna()):.1%} | proxy {cagr(sq_proxy.loc[ov]):.1%}\n")

sma50, sma250 = c.rolling(50).mean(), c.rolling(250).mean()
roc = c / c.shift(20) - 1
roc_slope = roc - roc.shift(5)  # acceleration (dV/dt)


def weights(model):
    above50, above250 = c > sma50, c > sma250
    below_both = (~above50) & (~above250)
    t = pd.Series(0.0, index=idx); s = pd.Series(0.0, index=idx)
    if model == "A: TQQQ if > 50d & 250d, else cash":
        t[above50 & above250] = 1.0
    elif model == "B: A + SQQQ if < 50d & 250d":
        t[above50 & above250] = 1.0; s[below_both] = 1.0
    elif model == "C: B + ROC accel/decel tranches (100/70/30)":
        long = above50 & above250
        t[long & (roc > 0) & (roc_slope > 0)] = 1.0
        t[long & (roc > 0) & (roc_slope <= 0)] = 0.7
        t[long & (roc <= 0)] = 0.3
        s[below_both] = 1.0
    elif model == "D: 250d only (core), TQQQ/cash":
        t[above250] = 1.0
    valid = sma250.notna() & roc_slope.notna()
    return t.where(valid, 0.0), s.where(valid, 0.0)


def bt(t, s, tq, sq, delay, cost=0.0015, start=None, cash=True):
    ht, hs = t.shift(delay + 1).fillna(0.0), s.shift(delay + 1).fillna(0.0)  # decided k, earns k+delay→k+delay+1
    turn = (ht.diff().abs() + hs.diff().abs()).fillna(0.0)
    cash_w = (1 - ht - hs).clip(lower=0)
    ret = ht * tq + hs * sq + (cash_w * rf if cash else 0) - turn * cost
    first = sma250.first_valid_index()
    ret = ret.loc[max(first, pd.Timestamp(start)) if start else first:].dropna()
    eq = (1 + ret).cumprod()
    yrs = len(ret) / 252
    dd = (eq / eq.cummax() - 1).min()
    sharpe = (ret - rf.reindex(ret.index)).mean() / ret.std() * np.sqrt(252)
    trades = (turn.loc[ret.index] > 1e-9).sum() / (yrs * 52)
    yearly = (1 + ret).groupby(ret.index.year).prod() - 1
    return dict(cagr=eq.iloc[-1] ** (1 / yrs) - 1, dd=dd, sharpe=sharpe, tpw=trades, yearly=yearly,
                win=f"{ret.index[0].date()}→{ret.index[-1].date()}")


def row(name, m):
    return f"| {name} | {m['cagr']:.1%} | {m['dd']:.1%} | {m['sharpe']:.2f} | {m['tpw']:.2f} | {m['win']} |"


hdr = "| Model | CAGR | Max DD | Sharpe(excess) | Trades/wk | Window |\n|---|---:|---:|---:|---:|---|"
models = ["D: 250d only (core), TQQQ/cash", "A: TQQQ if > 50d & 250d, else cash",
          "B: A + SQQQ if < 50d & 250d", "C: B + ROC accel/decel tranches (100/70/30)"]

bh = pd.Series(1.0, index=idx)
for label, tq, sq, start in [("PROXY 1986–2026, naive 3x (no financing) — how most marketing backtests are run",
                              tq_proxy_naive, -3 * r, None),
                             ("PROXY 1986–2026, honest (3x − 2×T-bill − 0.95% ER)", tq_proxy, sq_proxy, None),
                             ("REAL TQQQ/SQQQ 2010–2026", tq_real, sq_real, "2010-03-01")]:
    print(f"## {label}\n{hdr}")
    print(row("NDX buy & hold", bt(bh, bh * 0, r, r, 0, cost=0, start=start, cash=False)))
    for m in models:
        t, s = weights(m)
        for d in (0, 1):
            print(row(f"{m} · delay {d}", bt(t, s, tq, sq, d, start=start)))
    print()

# Regime claims (honest proxy, model C, delay 0)
t, s = weights(models[3])
m = bt(t, s, tq_proxy, sq_proxy, 0)
y = m["yearly"]
print("## Document's regime claims vs model C (honest proxy, delay 0)")
claims = {2000: "+200%", 2001: "+152%", 2008: "+83%", 2009: "+155%", 2020: "+469%", 2021: "+81%", 2022: "insulated"}
for yr, claim in claims.items():
    print(f"  {yr}: claimed {claim:>9} | model C {y.get(yr, float('nan')):+.0%} | NDX {((c[c.index.year==yr].iloc[-1]/c[c.index.year<yr].iloc[-1])-1):+.0%}")
for name, real in (("since 2022", "2022-01-01"),):
    mm = bt(t, s, tq_real, sq_real, 0, start=real)
    print(f"  Model C on real ETFs {name}: CAGR {mm['cagr']:.1%}, max DD {mm['dd']:.1%}")
