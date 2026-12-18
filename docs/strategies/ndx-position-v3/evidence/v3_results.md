NDX 1985-10-01 → 2026-12-17 (partial bar dropped if session open)

CAGR / max DD / excess Sharpe

| Model | Proxy 1986– | Real 2010– (TR) | Real 2022– | Worst day / 21d (proxy) | Switches/yr (max yr) |
|---|---|---|---|---|---|
| Benchmark (NDX+1% div / QQQ TR) | 15.2% / -82% / 0.56 | 18.5% / -35% / 0.84 | 11.7% / -35% / 0.42 | -15% / -37% | 0.0 (1) |
| A · delay 0 | 11.1% / -53% / 0.43 | 17.3% / -37% / 0.72 | 14.2% / -21% / 0.53 | -15% / -27% | 12.1 (24) |
| A · delay 1 | 11.3% / -52% / 0.44 | 16.2% / -44% / 0.68 | 11.6% / -21% / 0.42 | -15% / -33% | 12.1 (24) |
| B · delay 0 | 12.9% / -57% / 0.49 | 17.8% / -37% / 0.71 | 10.6% / -35% / 0.37 | -15% / -30% | 11.5 (22) |
| B · delay 1 | 12.4% / -50% / 0.47 | 16.3% / -39% / 0.65 | 7.5% / -35% / 0.26 | -15% / -34% | 11.5 (22) |
| C · delay 0 | 16.7% / -71% / 0.52 | 20.6% / -46% / 0.69 | 8.4% / -45% / 0.29 | -30% / -51% | 6.3 (23) |
| C · delay 1 | 15.7% / -74% / 0.50 | 17.7% / -51% / 0.62 | 4.1% / -50% / 0.17 | -30% / -57% | 6.3 (23) |
| D ref: TQQQ>250d · delay 0 | 18.7% / -88% / 0.54 | 27.3% / -61% / 0.71 | 6.9% / -59% / 0.30 | -45% / -69% | 6.3 (23) |

## Gates — Candidate A (decides verdict)
| Gate | Result | Evidence |
|---|---|---|
| 1 Excess Sharpe proxy > benchmark | ❌ | 0.43 vs 0.56 |
| 2 Excess Sharpe real > QQQ TR | ❌ | 0.72 vs 0.84 |
| 3 Max DD real > −50% | ✅ | -36.7% |
| 4 Max DD proxy > benchmark (target −60%) | ✅ | -53.2% vs -82.5% |
| 5 CAGR real 2022– > 0 | ✅ | 14.2% |
| 6 ±20% parameter stability | ❌ | trend_window=200: 0.42/0.69/-34%; trend_window=300: 0.44/0.63/-38%; vol_window=16: 0.39/0.66/-31%; vol_window=24: 0.43/0.66/-37%; sigma_target=0.2: 0.37/0.64/-34%; sigma_target=0.3: 0.51/0.71/-33% |
| 7 Delay 1 ≥ benchmark − 0.05 | ❌ | proxy 0.44, real 0.68 |
| 8 Turnover ≤ 15/yr avg, ≤ 25 any year | ✅ | 12.1/yr proxy, 14.2/yr real, max year 24 |
| 9 Small-account costs: gate 2 holds | ❌ | 0.45 (CFD stress 0.39, CAGR 8.4%) |
| 10 A real Sharpe ≥ C | ✅ | 0.72 vs 0.69 |
| 11 No lookahead | ✅ | truncation-invariant held tier on 25 dates |

VERDICT A: FAIL (6/11 gates)

Time in tier (A, proxy window): {'cash': '26%', 'QQQ': '39%', 'QLD': '30%', 'TQQQ': '5%'}

| Year | 1987 | 2000 | 2001 | 2002 | 2008 | 2018 | 2020 | 2022 | 2023 | 2024 | 2025 | 2026 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Benchmark | +12% | -36% | -32% | -37% | -41% | -0% | +49% | -32% | +55% | +26% | +21% | +10% |
| A d0 | +8% | -8% | +3% | +2% | -14% | -2% | +52% | -11% | +35% | +33% | +24% | -4% |
| C d0 | +1% | -50% | +3% | +2% | -35% | -12% | +68% | -34% | +48% | +42% | +20% | -13% |
| D ref | -11% | -74% | +3% | +2% | -47% | -22% | +98% | -48% | +71% | +58% | +25% | -24% |
