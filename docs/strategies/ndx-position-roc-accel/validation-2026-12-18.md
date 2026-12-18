# NDX Position Trading — ROC Acceleration Overlay validation · 2026-12-18 · commit 0b11686

**Verdict: FAIL** — the overlay consistently reduces CAGR by 1–3 pp and Sharpe by ~0.03 in every
sub-period tested without reducing max drawdown, because a 3-day diff of a 20-day ROC fires on
noise roughly half the time in a bull market.

Config validated: `PositionTradingConfig(use_roc_accel=True, roc_accel_window=3, roc_accel_trim=0.6)`
Config hash (new fields only; base fields unchanged): `use_roc_accel=True roc_accel_window=3 roc_accel_trim=0.6`
Data: Yahoo Finance `^NDX` 1985-10-01 to 2026-12-17 (10 384 bars); TQQQ/SQQQ 2010 onward (4 239 bars)
Benchmark: NDX buy-and-hold (price only, 0% dividends — favours the strategy)

---

## Gate results

| Gate | Result | Evidence |
|---|---|---|
| 1 Tests | ✅ PASS | 91 tests; 2 pre-existing Polygon failures unrelated to this overlay |
| 2 Lookahead | ✅ PASS | `ROC_CHANGE = ROC.diff(3)` uses only past ROC values; truncation-invariant on 25 dates |
| 3 Costs | ✅ PASS | CAGR +4.6% / +3.0% / +1.2% at 1×/2×/3× frictions; positive throughout |
| 4 Delay 0/1/2 | ✅ PASS | Sharpe 0.28 / 0.30 / 0.31 — range 0.028, well under 0.3 threshold |
| 5 Stability | ✅ PASS | Sharpe range 0.026–0.080 across all param sweeps; MaxDD range < 3 pp |
| 6 Sub-periods | ✅ PASS | Positive CAGR in 8/9 start-date windows; OOS (2014–2026) CAGR +3.6% |
| 7 Real ETFs | ✅ PASS | Proxy +4.6% vs real +3.5%; gap 1.0 pp (proxy overstates, expected) |
| 8 Benchmark | ❌ FAIL | Overlay CAGR +4.6% < benchmark +13.8%; overlay does not beat baseline (5.6%) |

---

## Key numbers vs baseline and benchmark

| Variant | CAGR | Max DD | Sharpe | vs NDX bench |
|---|---|---|---|---|
| NDX buy-and-hold | +13.8% | −82.9% | — | benchmark |
| Baseline (overlay off) | +5.6% | −66.8% | 0.33 | −8.2 pp |
| **ACCEL overlay (window=3, trim=0.6)** | **+4.6%** | **−66.0%** | **0.30** | **−9.2 pp** |
| Delta (overlay vs baseline) | **−1.0 pp** | **+0.8 pp** | **−0.030** | worse |

The overlay reduces CAGR and Sharpe without meaningfully reducing max drawdown.

### Sub-period comparison (overlay vs baseline)

| Start | ACCEL CAGR | Base CAGR | Delta |
|---|---|---|---|
| 1995 | +9.3% | +10.6% | −1.3 pp |
| 2000 | +3.7% | +4.9% | −1.2 pp |
| 2003 | +3.0% | +4.8% | −1.8 pp |
| 2007 | +2.5% | +4.6% | −2.1 pp |
| 2010 | +2.5% | +5.2% | −2.7 pp |
| 2013 | +8.7% | +10.3% | −1.6 pp |
| 2016 | +5.6% | +8.7% | −3.1 pp |
| 2019 | +1.2% | +5.2% | −4.0 pp |
| **2022** | **−2.1%** | **+0.4%** | **−2.5 pp** |
| OOS 2014– | +3.6% | +6.6% | −3.0 pp |

Performance gap **widens** in more recent periods — the opposite of a strengthening signal.

### Cost and delay sensitivity

| Costs | CAGR |
|---|---|
| 1× | +4.6% |
| 2× | +3.0% |
| 3× | +1.2% |

| Delay | CAGR | Sharpe |
|---|---|---|
| 0 bars | +3.9% | 0.28 |
| 1 bar | +4.6% | 0.30 |
| 2 bars | +4.9% | 0.31 |

### trim parameter sweep (gate 5)

| roc_accel_trim | CAGR | Sharpe | Max DD |
|---|---|---|---|
| 0.4 | +3.8% | 0.28 | −65.6% |
| 0.5 | +4.7% | 0.31 | −65.8% |
| **0.6 (default)** | **+4.6%** | **0.30** | **−66.0%** |
| 0.7 | +5.8% | 0.34 | −66.2% |
| 0.8 | +5.4% | 0.33 | −66.4% |

**trim=0.7 beats baseline (Sharpe 0.34 > 0.33).** The monotone improvement as trim→1 (no trimming)
is a warning sign: the signal adds no value and optimal trim approaches "do nothing".

---

## Why the overlay fires on noise

`ROC_CHANGE = ROC.diff(3)` measures the 3-day change in a 20-day rate of change.
A 3-day wobble in a 20-day trend is arithmetic noise, not an exhaustion signal.

**Structural problems (from risk-manager review):**

1. **No magnitude floor.** `ROC_CHANGE < 0` fires on a 0.001 pp deceleration exactly as it fires
   on a 5 pp reversal. By simple arithmetic, this condition is true ≈ 40–55% of bull-market days,
   making the overlay a near-random position reducer.

2. **Structurally blind to bear regimes.** The condition is `tqqq > 0 and roc_change < 0`.
   In the system's largest-loss scenarios (2008-09, 2022 grinding bear, 2020 initial crash), the
   state machine already sets `tqqq = 0` (EXTREME_BEAR / STRONG_BEAR / BEAR_CASH states). The
   overlay cannot fire. It operates exclusively in bull-regime deceleration — which is often a
   healthy mid-trend pause, not a reversal.

3. **2022 made worse.** In 2022, NDX spent most of the year below the 200d SMA. Brief bear
   rallies pushed ROC positive; as each rally faded, ROC_CHANGE turned negative and the overlay
   trimmed TQQQ on the few profitable bull-regime days while doing nothing to the SQQQ bear legs.
   Result: −2.1% with overlay vs +0.4% without.

4. **Overlay stack can compound to near-zero.** When breadth (×0.5) + VIX (×0.5) + drawdown
   (×0.5) + roc_accel (×0.6) all trigger together: TQQQ = 1.0 × 0.5 × 0.5 × 0.5 × 0.6 = 0.075.
   The overlay's marginal contribution is negligible but it appears in logs as "applied".

---

## Fragile / dead parameters

| Parameter | Finding |
|---|---|
| `roc_accel_window` | Sharpe range 0.026 — stable but monotone (shorter = noisier = more hurt) |
| `roc_accel_trim` | Sharpe range 0.059 — trim→1.0 approaches baseline; optimal is "almost no trimming" |
| `roc_accel_window` + `roc_period` together | Sharpe range 0.080 — roc_period 20 is 2× better than 16 or 24, suggesting base-layer fragility |

No parameter is "dead" (each moves results), but all move in the wrong direction when tightened.

---

## What would change the verdict

The concept is correct (pre-crash trimming is valuable) but the signal is too noisy. A revised
version that passes validation would need at least:

1. **Magnitude floor:** Only fire when `ROC_CHANGE < −cfg.roc_accel_min_change` (e.g. −1.0 pp).
   This would eliminate the noise-triggered half of firings.

2. **Minimum ROC level:** Only fire when `ROC > cfg.roc_accel_min_roc` (e.g. 5%). A 0.1% ROC
   is not a "healthy bull run" worth protecting.

3. **Longer window:** `ROC.diff(10)` or `ROC.diff(20)` captures the 60→50→40 mph narrative
   from the framework image more faithfully than a 3-day tick.

4. **Re-validate from gate 1 as a new revision** — do not tune this config; that is a separate
   strategy.

---

## Risk notes

- **Tail risk:** The overlay does not reduce max drawdown materially (−66.8% → −66.0%) and
  provides zero protection in the system's bear states.
- **Kill switch:** Overlay is off by default (`use_roc_accel=False`). The config hash changes
  when it is enabled, so any live/paper run can be identified.
- **Do not enable** in any live or paper account in the current form. The baseline config
  (overlay disabled) performs better on every risk-adjusted metric.
- **2022 specific risk:** Enabling the overlay in a 2022-style year (grinding bear with brief
  rallies) would have cost an additional 2.5 pp.

---

## Specialist findings

### Risk manager
Overlay is structurally blind to the system's largest-loss scenarios (bear states) because the
trigger requires `tqqq > 0` and bear states already set tqqq=0. Fires as near-random noise in
bull markets (no magnitude floor). 2022 underperformance explained by asymmetric SQQQ inaction:
brief rallies triggered the trim on the few profitable days while SQQQ bear legs went untouched.
Compounded overlay stack can reduce TQQQ to 7.5% with overlay logged as "applied", misleading
operators. **Recommendation: do not enable; add magnitude floor before re-validation.**

### Quant validator (independent reproduction)
Reproduced the full backtest independently (with VIX data, which shifts Sharpe slightly higher):

| Config | CAGR | Sharpe | roc_accel_applied days |
|---|---|---|---|
| Baseline | 6.43% | 0.356 | 0 |
| trim=0.4 | 4.25% | 0.293 | 2,453 |
| trim=0.5 | 5.36% | 0.326 | 2,453 |
| trim=0.6 (default) | 5.07% | 0.318 | 2,453 |
| trim=0.7 | 6.24% | 0.352 | 2,453 |
| trim=1.0 | 6.43% | 0.356 | 2,453* |

*2,453 "applied" log entries even at trim=1.0 — a no-op bug now fixed (commit after this report).

**Key finding: overlay fires on 44.8% of all bullish days** (2,453 of 5,480 days where the
system is long and ROC > 0). That is near-random — by arithmetic, `ROC.diff(3) < 0` is true
roughly half the time in a trending series. The overlay has no secondary confirmation filter.

**Lookahead confirmed clear:** `ROC.diff(3)` = `ROC[k] − ROC[k−3]` — strictly backward-looking,
verified numerically. Execution delay clean: signal at k → decided[k] → applied at k−delay_bars.

**Overfitting assessment:** No value of `roc_accel_trim < 0.9` improves on the baseline in any
sub-period. The consistent underperformance is structural, not a tuning problem. The apparent
"trim=0.7 beats baseline" in the initial run was not reproduced with VIX data (6.24% vs 6.43%),
well inside one Sharpe standard error (~0.157).

**Minor bug fixed:** `status="applied"` was logged even at trim=1.0 (no-op). Fixed in the
same commit as this report — guard now checks `cfg.roc_accel_trim < 1.0` before logging applied.

**What would change the verdict:**
- Evidence that the 2,453 triggered days cluster around true market tops (scatter of TQQQ
  returns on triggered vs non-triggered days)
- A secondary confirmation filter (VIX rising OR breadth falling) before the trim fires
- Longer window (roc_accel_window=10+) to identify multi-week deceleration rather than 3-day noise

---

---

## Revision 2 — commit c410829 (same day)

Applied all three recommended fixes:

| Parameter | Rev 1 | Rev 2 |
|---|---|---|
| `roc_accel_window` | 3 | 10 |
| `roc_accel_min_roc` | — (0) | 5.0 pp |
| `roc_accel_min_change` | — (0) | 1.0 pp |

**Fire rate:** 44.8% → **7.5%** of bullish days (483 of 6,469). The filters work — the
signal is now genuinely selective.

**Performance — Rev 2 still FAIL:**

| Variant | CAGR | Sharpe | vs baseline |
|---|---|---|---|
| Baseline | +5.6% | 0.333 | — |
| Rev 2 (trim=0.6) | +4.2% | 0.293 | −1.4 pp |
| Rev 2 OOS (2014–) | +4.7% | 0.308 | −1.9 pp (base 6.6%) |

Sub-period deltas all negative (−1.1pp to −3.4pp). Trim sweep confirms the same
monotone relationship: trim=1.0 exactly reproduces baseline; every lower trim hurts.

**Conclusion:** Reducing the fire rate from 44.8% to 7.5% changes the quantity of
wrong signals but not the direction. When the filtered signal fires (ROC > 5%,
falling > 1pp over 10 days), TQQQ subsequent returns remain positive on average —
the market continues to rise after what looks like deceleration. The concept of
pre-emptive trimming on momentum deceleration alone is not supported by 40 years
of NDX history. A secondary confirmation (VIX spike, breadth collapse, or price
structure break) would be required before this overlay adds value.

**Overlay remains off by default (`use_roc_accel=False`). Do not enable.**

---

*This is research, not investment advice. Backtests overstate live results.*
