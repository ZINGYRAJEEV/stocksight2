# NDX Position Trading v3 — Trend-gated volatility ladder (QQQ / QLD / TQQQ / cash) — spec v1.0 (DRAFT)

Status: **draft**. Not backtested. Not approved for trading.
Owner: StockSight · Created: 2026-12-18 · Config hash: (set at build)
Supersedes: v2.0 (`stocksight/position_trading_strategy.py`), which FAILED validation on 2026-12-18
(`docs/strategies/ndx-position-v2/validation-2026-12-18.md`). v3 is a new strategy, not v2 tuned in place.

> These are hypotheses to test, not trading recommendations. Every parameter below was chosen before any
> v3 backtest was run, for the reasons given. Changing a parameter after seeing results makes it a new
> version that has to be validated again.

---

## 0. What v3 fixes (diagnosis from the v2.0 validation)

| v2.0 / framework problem (evidence) | v3 response |
|---|---|
| The SQQQ leg loses money: models B/C are negative on the proxy and on real ETFs | **No SQQQ.** Downtrend means cash (T-bills). |
| Too many parameters, some unused (`roc_strong_pct`, `atr_low`, breadth); results swing when `ma_regime` moves 200→160 (Sharpe 0.36→0.26, DD −67%→−84%) | ≤ 3 numeric parameters. Candidate B uses an ensemble of trend horizons to reduce dependence on one window. |
| "TQQQ if NDX > 250d" is the only rule that beats NDX on CAGR, but DD −88% (proxy) / −61% (real) and real Sharpe 0.71 < NDX 0.80 | Keep the 250d trend gate and **choose the leverage (1×/2×/3×) from realised volatility**, so 3× is held only when the market is calm. |
| Holding 3× in high volatility: decay ≈ L(L−1)/2·σ² a year = **19%/yr at σ = 25%**, 3%/yr at σ = 10% | The ladder steps down to QLD (2×) or QQQ (1×) as σ rises, so decay stays small. |
| Weekly-ish rebalancing with a ~$388 account and $1/trade = tens of % a year in fees | Risk can be cut any day, but leverage is only **raised** at the weekly review. Target < 15 switches a year. |
| Naive 3× proxy overstates by ~4 pts/yr | Honest proxies for all three instruments (section 2). |

---

## 1. Hypothesis (why it should work)

Three effects, each documented independently of this repo:

1. **12-month time-series momentum / trend.** An equity index above its ~1-year average has had higher
   average returns and much lower crash frequency than one below it (Moskowitz, Ooi & Pedersen 2012;
   Faber 2007; Hurst, Ooi & Pedersen 2017). The repo's own evidence (rule D) agrees. Sitting in cash during
   downtrends avoids most of the long bear markets (2000–02, 2008, 2022).
2. **Volatility clusters, but high volatility does not pay more.** Realised volatility over the last month
   predicts next month's volatility well, but does not predict higher returns. Scaling exposure inversely
   to recent volatility therefore raises Sharpe (Moreira & Muir 2017; Harvey et al. 2018, "The impact of
   volatility targeting").
3. **Leveraged-ETF decay grows with σ².** A daily-rebalanced L× fund loses about L(L−1)/2·σ² a year
   compared with L× the index. Holding TQQQ only when σ is low, and QLD/QQQ otherwise, avoids the worst
   of this decay.

**When it should stop working:** (a) V-shaped recoveries (2020): the 250d gate and the weekly-only
step-ups re-enter late; (b) long sideways markets around the 250d average: whipsaw costs; (c) gap crashes
that start from calm conditions (a 1987-style −20% day while holding 3× costs ~−60% in one day). A
volatility rule cannot react to a one-day gap; only lower leverage can.

---

## 2. Universe & data

- Signal series: `^NDX` daily close, 1985-10-01 → present (Yahoo). `^IRX` for T-bill rate (cash yield and
  financing cost). VIX is **not** used.
- Traded instruments (eToro): QQQ (1×, id 3006), QLD (2×, id 15727), TQQQ (3×, id 4465). Cash = USD balance.
- Real ETF history: QQQ from 1999-03, QLD from 2006-06, TQQQ from 2010-02. The "real" test window is
  **2010-03-01 → latest**, so all three are real for the whole window.
- Honest proxies (daily, rf = ^IRX/100/252):
  - QQQ proxy = r − 0.20%/252
  - QLD proxy = 2r − 1·rf − 0.95%/252
  - TQQQ proxy = 3r − 2·rf − 0.95%/252
  - cash = rf
- Benchmark dividends: `^NDX` is a price index. On the proxy window, buy-and-hold gets **+1.0%/yr**
  (added daily) as a conservative dividend allowance. On the real window, the benchmark is QQQ adjusted
  close (total return, after its fee).
- Missing data: if the NDX close, SMA250 or σ20 can't be computed on day k, the target is cash (tier 0).
  If ^IRX is missing, forward-fill it. If it is still missing, use 0.

---

## 3. Rules

### Shared definitions (all candidates)

```
C_k        = NDX close on day k (live, ~15:45 ET in production)
r_k        = C_k / C_{k-1} - 1
sigma_k    = stdev(r_{k-19..k}, ddof=1) * sqrt(252)        # 20-day realised vol, annualised
E_k        = SIGMA_TARGET / sigma_k                       # wanted leverage
vol_tier_k = 0 if E_k < 0.5 else 1 if E_k < 1.5 else 2 if E_k < 2.5 else 3
             # nearest available leverage; with SIGMA_TARGET = 25%:
             # 3 (TQQQ) if sigma <= 10%; 2 (QLD) if 10% < sigma <= 16.7%;
             # 1 (QQQ) if 16.7% < sigma <= 50%; 0 (cash) if sigma > 50%
INSTRUMENT = {0: cash, 1: QQQ, 2: QLD, 3: TQQQ}           # always 100% in one of them, never mixed
```

**Asymmetric ratchet (shared by A and B, keeps turnover low):**

```
held = 0 at start
each day k (after computing desired_k):
    if desired_k < held:                     # risk-reducing: act today
        held = desired_k
    elif desired_k > held and is_last_trading_day_of_week(k):   # risk-adding: only at weekly review
        held = desired_k
    # else keep held
```

Tie-breaks: `C_k == SMA` counts as **not** above (cash). `E_k` exactly at 0.5/1.5/2.5 rounds **up**
(the boundaries above use `<`). A week's last trading day is the last session before a weekend or
exchange holiday gap (holiday-shortened weeks review on their last session).

### Candidate A — Trend-gated volatility ladder (PRIMARY)

| # | Condition (at close k) | Target |
|---|---|---|
| 1 | C_k ≤ SMA250_k | desired = 0 (cash) |
| 2 | C_k > SMA250_k | desired = vol_tier_k (cash / QQQ / QLD / TQQQ) |
| 3 | Apply the asymmetric ratchet | held instrument |

### Candidate B — Multi-horizon trend ensemble, capped by the vol ladder

| # | Condition (at close k) | Target |
|---|---|---|
| 1 | n_k = count of {C_k/C_{k-63} > 1, C_k/C_{k-126} > 1, C_k/C_{k-252} > 1} | trend votes 0–3 |
| 2 | desired = min(n_k, vol_tier_k) | 0–3 |
| 3 | Apply the asymmetric ratchet | held instrument |

Leverage is only as high as both the trend votes and the volatility allow. With no single trend window,
the result should not depend on one window length, which is the fragility the v2.0 validation found.

### Candidate C — Control: trend gate + fixed 2× (QLD)

| # | Condition (at close k) | Target |
|---|---|---|
| 1 | C_k > SMA250_k | QLD |
| 2 | otherwise | cash |

Acts daily (no ratchet; only one risk-adding step exists). This is the simplest form of drawdown control
(less leverage). If A does not beat C, the volatility ladder adds nothing and the simpler rule wins.

Reference rows only (not candidates): NDX/QQQ buy-and-hold, rule D (TQQQ if > SMA250 else cash), v2.0.

---

## 4. Parameters

| Name | Default | Used by | Why this value (not fitted to results) |
|---|---|---|---|
| `TREND_WINDOW` | 250 | A, C | ~1 trading year: the standard 12-month time-series-momentum horizon. It is also the framework's long filter. Caveat: the repo picked 250 over 50/200 *after* seeing rule D; the ±20% test (200/300) checks that choice. |
| `VOL_WINDOW` | 20 | A, B | ~1 trading month: the convention in the volatility-managed-portfolio literature (Moreira & Muir use the previous month). Short enough to step down within days of a volatility spike. |
| `SIGMA_TARGET` | 25% | A, B | ≈ long-run realised volatility of NDX (rounded). This gives the strategy the **same risk budget as buy-and-hold**, so any gain has to come from Sharpe, not from extra risk. It also sets the TQQQ bar at σ ≤ 10%, where 3× decay is ≈ 3%/yr. |
| `TREND_SET` | {63, 126, 252} | B | 3/6/12 months: the standard TSMOM ensemble (Hurst, Ooi & Pedersen). |

Fixed by design, not tunable: tier boundaries (nearest integer leverage), weekly review day (last session
of the week), instruments (1×/2×/3×).

---

## 5. Execution & costs

- **Signal:** computed at ~15:45 ET on day k from the live NDX price, used as an estimate of C_k.
- **Trade:** placed by ~15:55 ET on day k (backtest **delay 0** = trade at close k). **Delay 1** (trade
  at close k+1) is also reported as the robustness case.
- **Switch:** a change of `held` = close the old instrument fully and open the new one with 100% of equity
  (one round trip). eToro takes dollar amounts, so no share rounding.
- **Cost scenarios (per side, on the traded notional):**
  - Base: 0.15% (spread + slippage), as in the v2.0 validation.
  - Small account: 0.15% + $1 / equity (≈ 0.41% at $388). This is the realistic case for the current account.
  - CFD stress: Small account, plus 3.0%/yr carry on QLD/TQQQ days. This is a placeholder until the eToro
    settlement type and overnight fee for QLD/TQQQ are confirmed with one minimal order.
- Cash earns rf. Max exposure 3× notional (TQQQ). No shorting, no SQQQ, no intraday stops.

---

## 6. Benchmark

- Proxy window (first valid SMA250 day ≈ 1986-10 → latest): NDX price + 1.0%/yr dividend allowance.
- Real window (2010-03-01 → latest): QQQ total return (adjusted close).
- Also reported: rule D, candidate C, v2.0.

Excess Sharpe is computed the same way as `framework_test.py`: mean(ret − rf) / std(ret) · √252.

---

## 7. Success criteria (decided BEFORE backtesting)

These gates apply to **Candidate A** at delay 0, base costs, unless a gate says otherwise. B and C are
scored the same way and reported, but **only A's result decides the verdict**. If A fails, B or C can't
be promoted on these same data; they would need new out-of-sample evidence (≥ 3 months paper trading)
because of multiple testing.

| # | Gate | Pass condition |
|---|---|---|
| 1 | Excess Sharpe, proxy | > benchmark (NDX + 1% div) Sharpe, 1986–2026 |
| 2 | Excess Sharpe, real | > QQQ total-return Sharpe, 2010-03 → latest |
| 3 | Max DD, real | better than −50% |
| 4 | Max DD, proxy | better than benchmark's max DD (≈ −83%). Reported; target better than −60% |
| 5 | Recent regime | CAGR > 0 on real ETFs from 2022-01-01 → latest |
| 6 | Parameter stability | each single change of ±20% (TREND_WINDOW 200/300, VOL_WINDOW 16/24, SIGMA_TARGET 20%/30%) keeps excess Sharpe within ±0.15 of base, on both windows, **and** still passes gates 2 and 3 |
| 7 | Timing | at delay 1, excess Sharpe ≥ benchmark − 0.05 on both windows (delay 1 must not destroy the edge) |
| 8 | Turnover | ≤ 15 switches/yr on average over both windows, and ≤ 25 in any single calendar year |
| 9 | Costs | at Small-account costs, gate 2 still passes. At CFD stress, results are reported. If gate 2 fails under CFD stress, live trading has to use real (non-CFD) instruments or a larger account |
| 10 | Must earn its complexity | A's real-window excess Sharpe ≥ Candidate C's |
| 11 | Lookahead | the signals don't change when the data are truncated at any date (same test as v2.0 gate 2) |

Also reported (not gates): CAGR, time in each tier, calendar-year returns (1987, 2000–02, 2008, 2018,
2020, 2022 called out), worst single day.

Pre-stated expectations, so a surprise is visible: A should have **lower CAGR than rule D** and spend most
uptrend time in QLD. Its value has to show up as higher Sharpe and shallower drawdown. If A shows a CAGR
far above D, treat that as a bug signal first.

---

## 8. Known risks / what would kill it

- **Gap risk from calm conditions.** Holding TQQQ when σ ≤ 10%, then a 1987-type day: about −60% overnight.
  The ladder does not protect against this. Only the low TQQQ allocation (rare σ ≤ 10%) limits it.
- **Late re-entry.** Fast V-recoveries (2020, 2023) will be missed for weeks to months.
- **Window choice was influenced by prior evidence.** 250 was singled out after the framework comparison.
  Gate 6 checks it, but some selection bias remains.
- **Instrument mismatch.** The signal uses the NDX index at 15:45, but the trade fills at the ETF's live
  spread. eToro may price QLD/TQQQ as CFDs with overnight fees (unconfirmed).
- **Small account.** At $388, $1 per trade is ≈ 0.26% per side. Turnover gate 8 matters more than any
  Sharpe decimal.
- **Regime change in volatility behaviour.** If high-volatility periods start to earn higher returns (a
  positive risk-return trade-off), volatility scaling stops adding Sharpe.

## 9. Build notes (for `/new-strategy` build step — no engine code here)

- New module; do not modify `PositionTradingConfig` in place. v2.0 stays for reference.
- Reuse `YahooPositionProvider` for ^NDX, ^IRX, QQQ, QLD, TQQQ, and the honest proxy formulas from
  `docs/strategies/ndx-position-v2/evidence/framework_test.py`, extended with QQQ and QLD.
- Output a daily decision record: C_k, SMA250, σ20, E, vol_tier, (B: n_k), desired, held, is_review_day.

## 10. Revision log

| Version | Date | Change | Reason | Re-validated? |
|---|---|---|---|---|
| 1.0 | 2026-12-18 | Initial draft: candidates A (primary), B, C; criteria pre-registered | v2.0 failed validation | No (not built) |
