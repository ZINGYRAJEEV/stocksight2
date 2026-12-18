"""NDX position trading v3 — trend-gated volatility ladder (spec: docs/strategies/ndx-position-v3/SPEC.md).

Pure, causal signal code shared by backtest and (later) paper/live use. No SQQQ, no shorting.
Tiers: 0 cash · 1 QQQ (1x) · 2 QLD (2x) · 3 TQQQ (3x); always 100% in one tier.

Candidates
  A (primary): desired = vol_tier if C > SMA(trend) else 0, then asymmetric ratchet
  B:           desired = min(#{C > C[-63], C > C[-126], C > C[-252]}, vol_tier), then ratchet
  C (control): QLD if C > SMA(trend) else cash, daily (no ratchet)
Ratchet: cut risk the same day; add risk only on the last trading day of the week.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass

import numpy as np
import pandas as pd

TIER_INSTRUMENT = {0: "CASH", 1: "QQQ", 2: "QLD", 3: "TQQQ"}


@dataclass(frozen=True)
class V3Config:
    trend_window: int = 250
    vol_window: int = 20
    sigma_target: float = 0.25
    candidate: str = "A"          # A | B | C

    def parameter_hash(self) -> str:
        return hashlib.sha256(json.dumps(asdict(self), sort_keys=True).encode()).hexdigest()[:12]


def vol_tier(sigma: pd.Series, sigma_target: float) -> pd.Series:
    e = sigma_target / sigma
    tier = pd.Series(np.select([e < 0.5, e < 1.5, e < 2.5], [0, 1, 2], default=3), index=sigma.index)
    return tier.where(sigma.notna() & (sigma > 0), 0).astype(int)


def review_days(index: pd.DatetimeIndex) -> np.ndarray:
    """True on the last session of each week (next session is in a later ISO week). Last bar: Friday only."""
    idx = pd.DatetimeIndex(index)
    iso = idx.isocalendar()
    key = (iso["year"].to_numpy() * 100 + iso["week"].to_numpy())
    out = np.zeros(len(idx), dtype=bool)
    out[:-1] = key[1:] != key[:-1]
    if len(idx):
        out[-1] = idx[-1].weekday() == 4
    return out


def desired_tiers(close: pd.Series, cfg: V3Config) -> pd.DataFrame:
    """Per-day decision record (causal: row k uses closes up to k)."""
    c = pd.to_numeric(close, errors="coerce").astype(float)
    r = c.pct_change()
    sma = c.rolling(cfg.trend_window).mean()
    sigma = r.rolling(cfg.vol_window).std(ddof=1) * np.sqrt(252)
    vt = vol_tier(sigma, cfg.sigma_target)
    above = (c > sma) & sma.notna()
    if cfg.candidate == "A":
        desired = vt.where(above, 0)
    elif cfg.candidate == "B":
        n = sum(((c > c.shift(w)) & c.shift(w).notna()).astype(int) for w in (63, 126, 252))
        desired = np.minimum(n, vt)
        desired = pd.Series(desired, index=c.index).where(c.shift(252).notna(), 0)
    elif cfg.candidate == "C":
        desired = above.astype(int) * 2
    else:
        raise ValueError(f"unknown candidate {cfg.candidate}")
    desired = pd.Series(desired, index=c.index).where(sma.notna() & sigma.notna(), 0).astype(int)
    return pd.DataFrame({"Close": c, "SMA": sma, "sigma": sigma, "vol_tier": vt, "desired": desired})


def held_tiers(close: pd.Series, cfg: V3Config) -> pd.DataFrame:
    rec = desired_tiers(close, cfg)
    rec["review"] = review_days(rec.index)
    if cfg.candidate == "C":
        rec["held"] = rec["desired"]
        return rec
    held, out = 0, []
    for d, rv in zip(rec["desired"].to_numpy(), rec["review"].to_numpy()):
        if d < held or (d > held and rv):
            held = int(d)
        out.append(held)
    rec["held"] = out
    return rec


def tier_weights(held: pd.Series) -> pd.DataFrame:
    w = pd.DataFrame(0.0, index=held.index, columns=["QQQ", "QLD", "TQQQ"])
    for tier, sym in ((1, "QQQ"), (2, "QLD"), (3, "TQQQ")):
        w.loc[held == tier, sym] = 1.0
    return w
