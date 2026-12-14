# NDX Systematic Position-Trading System (rules v2.0)

## Purpose

Daily-close NDX / TQQQ / SQQQ research and paper-trading tool. It does not predict
returns and is not investment advice. No live brokerage adapter is enabled.

## Rules (v2.0)

Regime -> trend strength -> momentum -> volatility sizing, then three overlays.

| Input | Definition |
|---|---|
| Regime | NDX close > 200-day SMA = bull, otherwise bear |
| Trend | 50-day SMA > 200-day SMA = strong |
| Momentum | 20-day ROC (%): >10 strong, 0..10 neutral, <0 weak (label only) |
| Volatility | ATR(20) / close: <1.5% low, 1.5-2.5% medium, >2.5% high (label only) |

| State | Condition | Target |
|---|---|---|
| STRONG_BULL | Above 200d, 50d > 200d, ROC > 0, ATR < 2.5% | 100% TQQQ |
| MODERATE_BULL | Above 200d, ROC >= 0 (trend or volatility not strong enough) | 75% TQQQ, 25% cash |
| WEAK_BULL | Above 200d, ROC < 0 | 50% TQQQ, 50% cash |
| EXTREME_BEAR | Below 200d, ATR > 3% (checked first) | 100% SQQQ |
| STRONG_BEAR | Below 200d, ROC < 0, 50d < 200d | 75% SQQQ, 25% cash |
| BEAR_RECOVERY | Below 200d, ROC > 0 | 100% cash |
| BEAR_CASH | Below 200d, otherwise (no confirmed bear trend) | 100% cash |
| UNKNOWN | Missing history or indicator values | 100% cash |

Overlays, applied in this order:

1. **Breadth** < 35% of Nasdaq stocks above their 200d SMA: TQQQ x0.5.
2. **VIX** > 35: TQQQ x0.5.
3. **Strategy drawdown**: equity -10% from peak: all positions x0.75; -15%: x0.50.
   The reduction latches and is released only at a new equity high.

Decisions worth knowing about:

- ROC exactly 0 above the 200d SMA is treated as MODERATE_BULL (spec only defined >0 and <0).
- EXTREME_BEAR is evaluated before BEAR_RECOVERY, so a high-volatility bear rally
  (ATR > 3%, ROC > 0) still shows 100% SQQQ, following the written rule literally.
- Momentum and volatility labels are displayed but do not change sizing.
- Parameters live in `PositionTradingConfig`; any change produces a new parameter hash.

## Unknown inputs

- **Breadth**: no data feed is built in. Without `--breadth-pct` (CLI) or the manual
  sidebar input (page) the filter is reported `unavailable` and skipped; it is never
  counted as a pass. It is always skipped in backtests (no historical breadth series).
- **VIX**: Yahoo `^VIX`, aligned by date; values older than 5 days are unknown.
- **Drawdown overlay**: needs strategy equity history, so it is `not_applicable` in
  single-day dry-runs and active only inside backtests.

## Backtest assumptions

- A target decided from the close of day k is held from the next close (`execution_delay_bars=1`)
  and earns the following close-to-close return. `execution_delay_bars=0` models near-close execution.
- Cost = (commission 0.10% + slippage 0.05%) x traded TQQQ/SQQQ weight; the cash leg is free.
- TQQQ = +3x NDX daily return and SQQQ = -3x NDX daily return are **proxies** used only when real ETF
  history is not supplied. Use `--real-etfs` for a real-data run (see "Real-data validation").
- No borrow, tax, margin-interest or bid/ask modelling; Sharpe uses a 0% risk-free rate.
- Output includes CAGR, volatility, Sharpe, max drawdown and duration, rebalance count,
  trades per week, turnover, NDX buy-and-hold comparison, 3x-proxy buy-and-hold drawdown,
  calendar-year returns, days per state and days each overlay was active.
- The rule source quotes expected improvements (CAGR, drawdown, Sharpe ranges). They are
  not verified here and must be judged from the backtest output.

## Execution

- `dry_run` / `paper`: calculate targets and share deltas against zero current holdings.
- `live`: blocked unless confirmation is given and the kill switch is off; there is no broker adapter.

## Real-data validation (no proxy)

```powershell
python scripts/run_position_trading.py --once --real-etfs --mode dry_run                      # Yahoo TQQQ/SQQQ
python scripts/run_position_trading.py --once --real-etfs --etf-source polygon --mode dry_run # Polygon/Massive
python scripts/run_position_trading.py --once --real-etfs --tqqq-csv tqqq.csv --sqqq-csv sqqq.csv
```

- The test window starts on the first date **both** TQQQ and SQQQ have data (2010-02-11), and every
  position-day uses real ETF returns. `proxy_fallback_days` must be 0 for a clean run; the output reports it.
- `backtest_proxy_same_window` re-runs the same rules on the +/-3x proxy over the identical window, and
  `real_data_validation` reports daily-return correlation, mean absolute daily error and total return of
  each real ETF against its proxy, so the size of the proxy error is explicit.
- **Polygon/Massive**: set `POLYGON_API_KEY` (or `MASSIVE_API_KEY`) in the environment or a `.env` file. The key is
  sent in an `Authorization` header and never appears in URLs, logs or errors. Bars are requested split-adjusted
  (`adjusted=true`, dividends excluded). TQQQ/SQQQ need a Stocks plan whose history reaches 2010; a plan with
  shorter history (e.g. 5 years) will give a shorter window. `I:NDX` index data needs an Indices plan, so NDX
  itself still comes from Yahoo unless you add that plan.
- **CSV**: a Polygon/Massive aggregates CSV (`t,o,h,l,c,v`, `t` in epoch milliseconds) or this tool's own cache
  format is accepted. Download one per ticker, e.g.
  `curl -H "Authorization: Bearer $POLYGON_API_KEY" -H "Accept: text/csv" "https://api.polygon.io/v2/aggs/ticker/TQQQ/range/1/day/2010-01-01/2026-12-14?adjusted=true&sort=asc&limit=50000" -o tqqq.csv`.
  Check the first rows are data, not an error message.

## Running

```powershell
python scripts/run_position_trading.py --once --mode dry_run
python scripts/run_position_trading.py --once --backtest --mode dry_run
python scripts/run_position_trading.py --once --mode dry_run --breadth-pct 30
cd stocksight; python -m unittest test_position_trading.py
```

The **NDX Position Trading** page (Algo Strategy section) shows the state, indicators,
overlay status and reasoning, and has fixed **Run dry-run screener** / **Run dry-run backtest**
buttons that invoke the commands above. It does not accept arbitrary shell commands.

## Data

Yahoo daily data for `^NDX`, `^VIX`, TQQQ and SQQQ, cached in `output/position_trading_cache/`
(one file per symbol and period; Polygon data is cached as `POLYGON_<ticker>.csv`).
Cache files older than 12 hours are refreshed; if a refresh fails the stale cache is used
and a warning is shown.

## Research diagnostics and paper account

Every backtest now also returns `analytics` (shown on the page under **Research diagnostics**):

- **Drawdown episodes**: the five deepest drawdowns with peak, trough, recovery, depth and bar counts; a drawdown
  still open at the end is always reported separately.
- **Rolling windows**: 36-month windows stepping 12 months, compared with NDX buy-and-hold (share profitable,
  share beating NDX, worst window).
- **Earlier vs later period**: a 70/30 split of the history. This is descriptive only; the rules have fixed
  parameters and nothing is fitted, so it is not a held-out test.
- **Strategy decay**: recent 252-day Sharpe against the strategy's own earlier baseline, flagged when more than
  0.5 lower (assumed thresholds, not tuned).

The **persistent paper account** is a local JSON ledger (`output/position_trading_paper/account.json`): cash,
shares, NAV history and the latched drawdown level. No broker is contacted.

```powershell
python scripts/run_position_trading.py --once --paper-step                # advance to the latest close
python scripts/run_position_trading.py --once --paper-step --paper-reset --paper-cash 50000
```

- Each step marks the account to the latest close, applies drawdown protection from the account's own NAV
  (-10% x0.75, -15% x0.50, released only at a new NAV high), rebalances at that close and charges
  commission + slippage. Fills at the decision close assume near-close execution; backtests default to next close.
- A step is refused (nothing written) if ETF prices for the allocation date are missing, a price is invalid, the
  date is earlier than the last step, or a rebalance would need negative cash. Repeating the same date is a no-op.
- Once an account exists, the dry-run share deltas use its NAV and holdings instead of assuming zero.

## Known limitations

- No breadth data feed, broker, scheduler, or alerting is connected. Polygon/Massive is supported for
  TQQQ/SQQQ bars only (no key is stored in the repository).
- Real-ETF history exists only from 2010-02-11, so the real-data window is about 16 years and
  excludes 2000-02 and 2008 for the ETFs themselves.
- ETF closes are split-adjusted but exclude dividends and the tool models no borrow, tax or margin costs.
- Rules are fixed as specified; no parameter fitting or out-of-sample validation has been done.
