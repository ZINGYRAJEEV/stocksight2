# NDX v3 (trend-gated volatility ladder) validation · 2026-12-18 · config `V3Config()` (250 / 20 / 25%, candidate A) · base commit `ce48c55`

**Verdict: FAIL (6 of 11 pre-registered gates).** v3 does what it was designed to do on risk — proxy max drawdown −53% vs −82% for buy-and-hold, worst month −27% vs −37%, positive through 2022–2026 — but it does **not** beat Nasdaq-100 buy-and-hold on risk-adjusted return (excess Sharpe 0.43 vs 0.56 proxy, 0.72 vs 0.84 real), so it fails. Per the spec, candidates B and C cannot be promoted on this data either.

Spec: [SPEC.md](SPEC.md) (rules and gates fixed before testing by the strategy-designer agent). Code: `stocksight/position_trading_v3.py` (+ `test_position_trading_v3.py`, 8 tests). Harness and raw output: [evidence/v3_harness.py](evidence/v3_harness.py), [evidence/v3_results.md](evidence/v3_results.md).

## How the team worked

| Agent | Role | Key input used |
|---|---|---|
| strategy-designer | Wrote the v3 spec: candidates A/B/C, a-priori parameters, 11 gates | Whole design and gate list |
| quant-validator | Audited the v2.0 validation method | Backtest timing confirmed correct; v2.0 FAIL confirmed (6.1% on a like-for-like basis vs NDX 13.8%); one Sharpe definition; claim wording fixed (below) |
| data-quality-auditor | Audited the price data | Dropped today's partial intraday bar; dividend-adjusted (total-return) real ETFs; dividend allowance on the NDX benchmark |
| risk-manager | Risk limits for eToro | Drawdown limits, $1-fee account-size maths, code gaps before automation (below) |

## Results (CAGR / max DD / excess Sharpe; delay 0 = trade at ~15:50 same day)

| Model | Proxy 1986–2026 | Real ETFs 2010–2026 (total return) | Real 2022–2026 | Switches/yr |
|---|---|---|---|---|
| **Benchmark** (NDX + 1% div · QQQ TR) | 15.2% / −82% / 0.56 | 18.5% / −35% / 0.84 | 11.7% / −35% / 0.42 | 0 |
| **A** · delay 0 | 11.1% / **−53%** / 0.43 | 17.3% / −37% / 0.72 | **14.2% / −21%** / 0.53 | 12 |
| A · delay 1 | 11.3% / −52% / 0.44 | 16.2% / −44% / 0.68 | 11.6% / −21% / 0.42 | 12 |
| B · delay 0 | 12.9% / −57% / 0.49 | 17.8% / −37% / 0.71 | 10.6% / −35% / 0.37 | 12 |
| C (QLD > 250d) · delay 0 | 16.7% / −71% / 0.52 | 20.6% / −46% / 0.69 | 8.4% / −45% / 0.29 | 6 |
| D ref (TQQQ > 250d) · delay 0 | 18.7% / −88% / 0.54 | 27.3% / −61% / 0.71 | 6.9% / −59% / 0.30 | 6 |

Calendar years (proxy): A lost −8% in 2000, +3% in 2001, +2% in 2002, −14% in 2008, −11% in 2022, while buy-and-hold lost −36%, −32%, −37%, −41%, −32%. A spends 26% of the time in cash, 39% in QQQ, 30% in QLD and only 5% in TQQQ.

## Gates — Candidate A

| # | Gate | Result | Evidence |
|---|---|---|---|
| 1 | Excess Sharpe proxy > benchmark | ❌ | 0.43 vs 0.56 |
| 2 | Excess Sharpe real > QQQ TR | ❌ | 0.72 vs 0.84 |
| 3 | Max DD real better than −50% | ✅ | −36.7% |
| 4 | Max DD proxy better than benchmark | ✅ | −53.2% vs −82.5% (target −60% also met) |
| 5 | CAGR real 2022– > 0 | ✅ | +14.2% |
| 6 | ±20% parameter stability | ❌ | Sharpe moves stay within ±0.15 (stable), but no variant passes gate 2 |
| 7 | Delay 1 ≥ benchmark − 0.05 | ❌ | proxy 0.44, real 0.68 |
| 8 | Turnover | ✅ | 12–14 switches/yr, max 24 in a year |
| 9 | Small-account costs ($1 on $388) | ❌ | real Sharpe 0.45; CFD stress 0.39, CAGR 8.4% |
| 10 | A beats control C | ✅ | 0.72 vs 0.69 |
| 11 | No lookahead | ✅ | truncation-invariant |

## What we learned

1. **On a fair basis (costs, financing, dividends), no tested NDX timing rule beats plain buy-and-hold on risk-adjusted return.** v2.0, the framework's documented rules, rule D and v3 A/B/C all fall short. The timing rules change the *shape* of returns, not the quality.
2. **v3 A is a genuine drawdown reducer.** Over 40 years it roughly halves the worst loss (−53% vs −82%) and stayed positive in 2001, 2002 and 2022–2026, for about 4 points less CAGR. That is a valid choice for someone who cannot sit through −80%, but it is a preference, not an edge, and it failed the pre-registered test.
3. **Leverage only paid for itself in the post-2010 bull market**; rule D's high CAGR comes with −61% to −88% drawdowns and is negative relative to the benchmark since 2022.
4. **The $1 fee kills it at $388.** At 12 switches a year, fees cost ~0.26% per side; Sharpe drops to 0.45.

## Corrections to the v2.0 report (from the quant-validator)

- v2.0 Sharpe was reported without the risk-free rate; like-for-like excess Sharpe is 0.27 (proxy) / 0.35 (real) vs NDX 0.51 / 0.81. Verdict unchanged.
- "+469% in 2020 needs far more than 3× leverage" was wrong: perfect month-by-month TQQQ/cash timing gives +474%. It needs near-perfect timing, which no documented rule achieves.
- 2009 (+155%) and 2021 (+81%) are consistent with simply holding TQQQ; 2008 (+83%) is close to holding SQQQ. Only 2000 (+200%) and 2001 (+152%) need near-perfect short timing.
- Rule D's edge over NDX is not statistically significant at delay 1 (t = 1.59), and it has lagged since 2022.

## Open items (not done)

- **Data:** the position-trading cache can store a partial intraday bar for 12 h (`position_trading_provider.py` cache lifetime). Backtests should drop an unfinished bar; live signals at 15:45 intentionally use it. The v2.0 engine still uses price-only ETF closes and no cash interest.
- **Before any automation on eToro (risk-manager):** portfolio-level exposure cap, one-run-per-signal-date idempotency, fill confirmation, a single kill switch with auto-trips, `ETORO_MAX_ORDER_USD` ≤ sleeve, leverage forced to 1, and confirmation of QLD/TQQQ settlement (real vs CFD) with one minimal order. No change was made to live trading code.

## Recommendation

- Do not automate v2.0, the framework rules, rule D or v3 with real money.
- If lower drawdowns matter more than return, v3 A can be **paper-traded** (≥ 3 months) as a risk-reduction overlay; it may not be promoted to real money on this evidence.
- For the current account size, buy-and-hold QQQ (one trade, total-return benchmark) beat every timing rule tested on risk-adjusted return.

*Research, not investment advice. Backtests overstate live results.*
