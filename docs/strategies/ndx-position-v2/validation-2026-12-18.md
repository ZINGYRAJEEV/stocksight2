# NDX Systematic Position Trading v2.0 — validation vs. "Multi-Strategy Systematic Position Trading Framework" · 2026-12-18 · config `17ee37533319` · commit `ce48c55`

> Reviewed 2026-12-18 by the quant-validator and data-quality-auditor agents; corrections applied below. v2.0 Sharpe figures in §2 are rf = 0; excess Sharpe is 0.27 (proxy) / 0.35 (real) vs NDX 0.51 / 0.81. Follow-up: [v3 validation](../ndx-position-v3/validation-2026-12-18.md).

**Verdict: FAIL** — v2.0 trails NDX buy-and-hold on return *and* risk-adjusted return on both proxy (1986–2026) and real TQQQ/SQQQ (2010–2026) data. The framework's headline numbers could not be reproduced from its documented rules and are internally inconsistent with 3× ETFs.

Data: Yahoo `^NDX` daily OHLC 1985-10-01 → 2026-12-18 (10,385 bars, ~41 years), `^VIX`, `^IRX` (T-bill, for financing/cash), real TQQQ/SQQQ from 2010-02-11. eToro instrument and quote data checked live (read-only).

## 1. Rule-by-rule comparison

| Framework rule | v2.0 today | Match? |
|---|---|---|
| Long trend filter: NDX close vs **50d and 250d** SMA; exit on a close below **either** | Regime = **200d** SMA; 50d only used as "50d > 200d" for the 100% tier | ❌ different windows and exit logic |
| ROC **acceleration / deceleration** (change in velocity) trims 100 → 70 → 30 | ROC **level** (20d ROC > 0 / < 0); `roc_strong_pct` is dead (no effect) | ❌ level, not acceleration |
| Long mean-reversion oversold engine (buy panics inside uptrends) | none | ❌ missing |
| Short mean-reversion overbought engine (fade rallies in downtrends) | none (bear rallies → cash) | ❌ missing |
| SQQQ when below the 250d / short trend; SQQQ hedge sizing engine | SQQQ 75% (strong bear) / 100% (extreme-ATR bear) | ⚠️ similar idea, different triggers |
| Cash in choppy markets | Bear-cash / bear-recovery states | ✅ |
| Tranche sizing around a core (100/70/30) | 100 / 75 / 50 tiers + VIX, breadth, drawdown overlays | ⚠️ similar idea |
| Execute ~15:50 ET same day (≈ delay 0) | Backtest default: next close (delay 1) | ⚠️ different timing |
| 42-year NDX backtest (1985→) | NDX from 1985-10 via Yahoo; Polygon provider exists | ✅ history depth matches |
| Automated close-window run (AWS scheduler, retries, SMS) | CLI + page; dry_run/paper only; no scheduler, no broker link | ❌ no live path |
| Broker: Fidelity / Alpaca, share-delta rebalance | `calculate_share_deltas` exists; not wired to any broker (eToro client exists separately) | ❌ not connected |

## 2. Gates — v2.0

| Gate | Result | Evidence |
|---|---|---|
| 1 Tests | ✅ | 66/68 pass; the 2 failures are the known Polygon test issues (python-dotenv missing in .venv, pandas index mismatch), not the engine |
| 2 Lookahead | ✅ | truncation-invariant |
| 3 Costs | ⚠️ | proxy CAGR 6.4% → 5.2% (2×) → 3.5% (3×); real 7.3% → 3.5% (3×) |
| 4 Timing | ⚠️ | delay 0 **worse** than delay 1 (proxy 4.7% vs 6.4%; real 5.3% vs 7.3%) — edge depends on timing; same-day close execution (the framework's method) lowers v2.0's return |
| 5 Parameters | ❌ | `ma_regime` 200→160: Sharpe 0.36→0.26, max DD −66.8%→−84.3%. Dead: `roc_strong_pct`, `atr_low`, breadth inputs (no data) |
| 6 Sub-periods | ⚠️ | proxy start-2022 3.0%; real start-2022 **0.3%** CAGR |
| 7 Real vs proxy | ✅ understood | 3× proxy calibrated against real TQQQ 2010–2026 (below) |
| 8 Benchmark | ❌ | proxy 6.4% / −66.8% vs NDX 13.8% / −82.9%; real 7.3% / −45.4% vs NDX 17.7% / −35.6% |
| 9 Risk | ⚠️ | worst years 2011 −29.8%, 2000 −23.9%, 2001 −23.0%; no live path, so no live risk yet |

## 3. Testing the framework's documented rules on the same data

The 7 sub-models are not fully specified, so only the rules the document states precisely were coded (scratch script, honest costs: 3× index − 2× T-bill financing − 0.95% expense ratio; 0.15% per side trading cost; idle cash earns T-bills).

**Proxy calibration (TQQQ buy-and-hold, 2010–2026):** real 38.6% CAGR; naive 3× proxy 42.5% (overstates by ~4 pts a year); 3× − financing − ER proxy 36.9%. SQQQ: real −52.8%, proxy −52.9%. A naive 3× backtest — the usual way — inflates leveraged results noticeably over 40 years.

| Model (delay 0 = ~15:50 same-day) | Honest proxy 1986–2026 | Real ETFs 2010–2026 |
|---|---|---|
| NDX buy & hold | 14.1% / −82.9% / Sharpe 0.52 | 17.6% / −35.6% / 0.80 |
| D: TQQQ if > 250d, else cash | **18.7% / −88.4% / 0.54** | **26.9% / −60.9% / 0.71** |
| A: TQQQ if > 50d **and** 250d, else cash | 13.9% / −87.1% / 0.45 | 16.3% / −52.1% / 0.55 |
| B: A + SQQQ when below both | −5.6% / −99.3% / 0.21 | −5.4% / −86.0% / 0.13 |
| C: B + ROC accel/decel tranches 100/70/30 | −5.2% / −98.3% / 0.18 | −6.4% / −78.2% / 0.07 |

(CAGR / max DD / excess-return Sharpe.) Delay 1 lowers every model by 1.5–5.4 pts of CAGR. On this same basis (honest proxy, T-bill cash) v2.0 is 6.1% / −66% / 0.26.

Findings:
- **The SQQQ leg destroys returns.** Holding SQQQ whenever NDX is below its moving averages loses to volatility decay and bear-market rallies (B and C lose money on both datasets). The framework's claim that SQQQ turns crashes into "accumulation events" does not hold for simple MA triggers.
- **Simplest is best but still not a clear win.** "250d only, TQQQ/cash" is the only tested rule with higher CAGR than NDX, but the edge is not statistically significant at delay 1 (t = 1.59), it has lagged NDX since 2022, and its drawdowns are deeper.

### Headline claims vs evidence

| Claim | Check |
|---|---|
| ~80% CAGR over 42 years | Arithmetically implausible: $10k × 1.8^42 ≈ $500 trillion. The best documented rule here: 18.7% (proxy). |
| +469% in 2020 | Real TQQQ returned about +110% in 2020 (NDX +48%). +469% requires near-perfect month-by-month timing (a perfect monthly TQQQ/cash oracle gives +474%); no documented rule gets close (Model C −10%). |
| +200% (2000), +152% (2001), +83% (2008), +155% (2009) | Model C: −22%, −47%, −3%, −1%. 2009 and 2021 match simply holding TQQQ, and 2008 is close to holding SQQQ; only 2000 and 2001 need near-perfect short timing. |
| "Insulated in 2022" | Model C −19%; v2.0 real-ETF return since 2022 only 0.3% CAGR. |
| 350 strategies tested, 7 kept | Multiple-testing risk: with 350 trials, the best 7 will look good by chance unless validated out-of-sample. No out-of-sample evidence given. |
| Live ~40%/yr, $200k → $1M | Unverified marketing (self-reported, single 2022–2024 period — a strong NDX bull run). |

The framework's philosophy (simple rules, no discretion, automation, accept drawdowns) is sound. Its performance numbers are not reproducible from what it discloses and should not be used as targets.

## 4. eToro execution check

| Item | Result |
|---|---|
| Instruments | TQQQ (id 4465), SQQQ (id 4459), QQQ (3006), QLD 2× (15727), NSDQ100 index CFD (28) are all listed and quoting |
| Settlement | Your AAPL test order settled REAL. ETFs for EU accounts may be offered only as CFDs (PRIIPs/KID rules). **Must be confirmed with one small TQQQ order before automating** — a CFD adds daily overnight fees, which would change the economics |
| Costs | The $10 AAPL order cost $1.00 (10%). At ~1 rebalance a week with a ~$388 account, fees alone could be tens of percent a year. The framework only works with a much larger account or far fewer trades |
| Timing | Framework trades ~15:50 ET. The eToro client has no scheduler and no "near-close" mode; eToro market orders fill at the live spread |
| Fractional | eToro accepts dollar amounts, so % allocations map directly (no share-delta rounding needed) |
| Safety | Every eToro open passes `risk_gate` and the USD exposure cap; closes are never blocked. The NDX engine itself is dry_run/paper only and is **not** connected to eToro |

## 5. What would change the verdict

1. Pre-register a v3 spec (via `/new-strategy`) based on the one surviving rule — 250d trend, TQQQ/cash, no SQQQ — with a drawdown control, and validate it from gate 1. Do **not** tune v2.0 in place.
2. Make the honest 3× proxy (financing + ER) the default in `run_position_backtest`.
3. Add same-day near-close execution (delay 0 using ~15:50 prices) as an explicit, tested mode.
4. Confirm TQQQ settlement type and fees on eToro with one minimal order before any automation.
5. Paper-trade any candidate for ≥ 3 months before real money.

*Research, not investment advice. Backtests overstate live results.*
