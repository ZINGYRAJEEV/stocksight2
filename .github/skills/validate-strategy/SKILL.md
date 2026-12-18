---
name: validate-strategy
description: "Validate a StockSight trading strategy before trusting it with money: lookahead audit, cost/delay stress, parameter sensitivity, sub-period and out-of-sample checks, proxy-vs-real data, risk review, and a PASS / CONDITIONAL / FAIL verdict. Use when the user asks to validate, stress-test, audit, sanity-check, or compare a strategy or a parameter change (NDX position trading v2.0, RSI-Supertrend, bottom-signal, or any new strategy in stocksight/)."
---
<!-- Generated from .claude/skills/validate-strategy/SKILL.md by scripts/sync_ai_experts.py — edit the source, not this file. -->

# Validate a trading strategy

Goal: decide, with evidence, whether a strategy (or a change to one) deserves trust. Default stance is
**skeptical**: a strategy is unproven until it survives every gate below. Never tune parameters during
validation; if you change something, that is a new strategy revision and must be re-validated from gate 1.

## 0. Identify what is being validated

| Strategy | Engine | Config | Existing tests |
|---|---|---|---|
| NDX position trading v2.0 (TQQQ/SQQQ/cash) | `stocksight/position_trading_strategy.py` (`run_position_backtest`), analytics in `position_trading_analytics.py` | `PositionTradingConfig` (frozen, `parameter_hash()`) | `stocksight/test_position_trading.py` |
| RSI + Supertrend swing | `stocksight/rsi_supertrend_backtest.py` (`run_backtest`, `scan_universe_backtest`) | `BacktestConfig`, `config_for_profile` | none yet |
| Bottom-confirmation signal | `stocksight/backtest_bottom_signal.py` (event study, forward returns) | module constants | `stocksight/test_bottom_confirmation.py` |
| Anything new | wherever `/new-strategy` put it | its config dataclass | its test file |

Record: strategy name, config hash or exact parameters, data source, date range, and git commit (`git rev-parse --short HEAD`).

Python: use `.venv/Scripts/python.exe` (has pandas/yfinance). Modules import each other by bare name, so
either run from `stocksight/` or put `stocksight/` on `sys.path`.

## 1. Gates (run in order, stop at the first hard FAIL)

1. **Unit tests pass** — `cd stocksight && ../.venv/Scripts/python.exe -m unittest test_position_trading -v` (or the strategy's test file).
2. **No lookahead** (hard gate) — results up to date *d* must not change when bars after *d* are removed.
   Signals decided on close *k* may only trade at close *k+1* or later unless the user explicitly models
   near-close execution. Look for `shift(-…)`, `.iloc[i+1]` inside signal code, full-sample normalisation
   (z-scores/min-max over the whole series), `center=True` rolling windows, and fundamentals/universes taken from today.
3. **Realistic frictions** — survives 2× and 3× costs; slippage on leveraged ETFs and small caps is larger than you think.
4. **Execution timing** — results are similar for delay 0/1/2 bars. A big gap means the edge lives in the timing, not the rule.
5. **Parameter stability** (hard gate) — ±20% on every parameter should move Sharpe by < 0.3 and max DD by < 10 pp.
   A single sharp peak means overfit. Parameters that change nothing are dead code: flag them.
6. **Sub-periods / out-of-sample** — positive in most start-date windows and in the later 30% split
   (`period_split`), rolling 3y windows (`rolling_window_stats`), no `decay` flag (`strategy_decay`).
7. **Real data vs proxy** — for leveraged ETFs, compare `--real-etfs` against the ±3× proxy over the same window;
   tracking error and volatility decay must be understood, not assumed away.
8. **Benchmark** — beats buy-and-hold on a **risk-adjusted** basis (Sharpe, max DD, Calmar) or has a stated reason not to
   (e.g. lower drawdown is the goal). Report CAGR next to NDX/Nifty buy-and-hold every time.
9. **Risk review** — worst year, longest drawdown, worst single day, behaviour in 2000-02, 2008, 2020, 2022;
   leverage and gap risk; kill switch / live-mode still blocked.

## 2. Run it

**NDX position trading (and config variants)** — the bundled script does gates 2–6 automatically:

```bash
.venv/Scripts/python.exe .claude/skills/validate-strategy/scripts/position_robustness.py
.venv/Scripts/python.exe .claude/skills/validate-strategy/scripts/position_robustness.py --override vix_threshold=30   # a proposed change
.venv/Scripts/python.exe .claude/skills/validate-strategy/scripts/position_robustness.py --real-etfs --checks baseline,costs,delay
```

Takes ~30 s on cached data. Add `--json <path>` to keep raw numbers. Then run the real-ETF validation
(`python scripts/run_position_trading.py --once --real-etfs --mode dry_run`) for gate 7.

**Other strategies** — write a throwaway script in the scratchpad that reproduces the same checks with that engine:
truncation-invariance test, cost multipliers, ±20% parameter grid, start-date windows, 70/30 split, benchmark.
For event studies (bottom signal), use hit rate and median forward return vs. a random-date baseline with the
same count, and report sample size; fewer than ~30 events is "insufficient evidence", not a pass.

## 3. Bring in the specialists (for a full review)

Launch in parallel, each with the strategy name, config, and the robustness report path:
- `quant-validator` agent — backtest correctness, lookahead, overfitting, statistics.
- `risk-manager` agent — drawdown, leverage, tail and operational risk, position sizing.
- `data-quality-auditor` agent — gaps, adjustments, alignment, point-in-time/survivorship, cross-source checks.
- `execution-safety-reviewer` agent — only if the strategy places live or paper orders: every order must pass
  `stocksight/risk_gate.py` (kill switch, size/value/daily limits, stop-leg handling).

Merge their findings; where they disagree, show both views.

## 4. Report

Write `docs/strategies/<strategy-slug>/validation-YYYY-MM-DD.md` (committed; `output/` is git-ignored):

```markdown
# <Strategy> validation · <date> · config <hash> · commit <sha>
**Verdict: PASS | CONDITIONAL | FAIL** — one sentence why.

| Gate | Result | Evidence |
|---|---|---|
| 1 Tests | ✅ | 42 passed |
| 2 Lookahead | ✅ | truncation-invariant on 25 dates |
| ... | ⚠️ / ❌ | number + one line |

## Key numbers (vs benchmark)
## Fragile parameters / dead parameters
## Risk notes
## What would change the verdict
```

Verdict rules: any hard-gate fail (2 or 5) or Sharpe below benchmark with a deeper drawdown → **FAIL**.
Soft-gate warnings only → **CONDITIONAL** (list the conditions). Everything green → **PASS**, still
"paper trade for ≥ 3 months before real money".

Always end with: this is research, not investment advice; backtests overstate live results.
