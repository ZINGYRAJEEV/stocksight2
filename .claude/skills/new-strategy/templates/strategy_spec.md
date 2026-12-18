# <Strategy name> — spec v1.0

Status: draft | approved | validated | retired
Owner: <name> · Created: <YYYY-MM-DD> · Config hash: <filled after build>

## 1. Hypothesis (why it should work)
<One paragraph. The economic or behavioural reason for the edge, and when it should stop working.>

## 2. Universe & data
- Instruments:
- Bar size / horizon:
- Data source(s) and history start:
- Inputs that may be missing, and what happens then (default = flat/cash):

## 3. Rules (plain English, no ambiguity)
| # | Condition | Action / target |
|---|---|---|
| 1 | | |

Tie-breaks and edge cases (e.g. value exactly at threshold):

## 4. Parameters (keep ≤ 8)
| Name | Default | Why this value (not fitted to results) |
|---|---|---|

## 5. Execution & costs
- Signal computed at: <close of day k>
- Trade executed at: <close of day k+1 / next open>
- Commission + slippage per side:
- Position sizing / max exposure / leverage:
- Stop or exit rules:

## 6. Benchmark
<e.g. NDX buy-and-hold, Nifty 50 buy-and-hold, existing v2.0 position strategy>

## 7. Success criteria (decided BEFORE backtesting)
- [ ] Sharpe ≥ benchmark (or: max DD at least X pp better with CAGR ≥ Y%)
- [ ] Max drawdown ≤ __%
- [ ] Survives 2× costs with Sharpe > __
- [ ] Positive in ≥ __ of __ start-date windows; later 30% not worse than earlier 70% by more than __
- [ ] ±20% on each parameter moves Sharpe < 0.3

## 8. Known risks / what would kill it

## 9. Revision log
| Version | Date | Change | Reason | Re-validated? |
|---|---|---|---|---|
| 1.0 | | initial | | |
