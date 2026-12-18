---
name: new-strategy
description: "Design and build a NEW trading strategy in StockSight the disciplined way: written hypothesis first, pre-registered rules and success criteria, then a pure no-lookahead engine with a frozen config + parameter hash, tests, CLI/page wiring, and an automatic hand-off to /validate-strategy. Use when the user wants to create, invent, prototype, or brainstorm a new trading strategy, signal, screener rule set, or a 'v3' of an existing one."
---
<!-- Generated from .claude/skills/new-strategy/SKILL.md by scripts/sync_ai_experts.py — edit the source, not this file. -->

# Create a new trading strategy

Order matters: **idea → spec → code → tests → validation**. Do not write engine code before the spec is
agreed, and do not look at backtest results while choosing rules (that is how overfitting starts).

## 1. Shape the idea (with the user)

Pin down, asking only what you cannot infer:
- **Market & instruments** — US (NDX, QQQ, TQQQ/SQQQ, single stocks) or India (Nifty, NSE universe via `nse_universe.py`).
- **Horizon** — intraday, BTST/swing (days), position (weeks–months).
- **Edge hypothesis** — *why* should this make money? (trend persistence, mean reversion after panic,
  post-earnings drift, volatility risk premium…). One paragraph, economic reason, not a chart pattern.
- **What it replaces or complements** — compare against the existing strategies in `stocksight/`
  (position trading v2.0, RSI-Supertrend, bottom confirmation, stage-2 momentum, PEAD, BTST, intraday autopilot).

For brainstorming, launch the `strategy-designer` agent; it returns 2–3 candidate specs with trade-offs.

## 2. Write the spec (pre-registration)

Copy `.claude/skills/new-strategy/templates/strategy_spec.md` to `docs/strategies/<slug>/SPEC.md` and fill every section:
rules in plain English, every parameter with its default *and why that value*, data needs, execution
timing, costs, benchmark, and **success criteria decided now** (e.g. "Sharpe ≥ NDX buy-and-hold, max DD ≤ 35%,
survives 2× costs"). Get the user's OK on the spec before coding. Keep parameters few (≤ 8 is a good ceiling).

## 3. Build the engine

Follow the position-trading engine's conventions (`stocksight/position_trading_strategy.py`); start from
`.claude/skills/new-strategy/templates/strategy_module.py`:

- `stocksight/<slug>_strategy.py` with
  - `@dataclass(frozen=True) class <Name>Config` + `parameter_hash()` — any parameter change = new hash.
  - `compute_indicators(df, cfg)` — only trailing windows; no `shift(-n)`, no `center=True`, no full-sample scaling.
  - `evaluate(df, cfg) -> Signal` for the latest bar (pure, no I/O).
  - `run_backtest(df, cfg, commission_pct, slippage_pct, execution_delay_bars=1)` returning a result dataclass
    with an `equity_curve` DataFrame (`Equity` + benchmark column) so `position_trading_analytics.build_analytics` works on it.
- Data via existing providers (`position_trading_provider.YahooPositionProvider`, `breeze_data.py`,
  `screener_in_data.py`); cache under `output/`.
- Unknown inputs are **unknown**, never silently "pass" (see how breadth is handled in v2.0).
- Optional UI: `stocksight/<slug>_page.py` + register in `navigation_pages.py`; optional CLI in `scripts/run_<slug>.py`.
- No live order routing. Dry-run / paper only, like the existing kill-switch design.

## 4. Tests

`stocksight/test_<slug>.py` (unittest, deterministic synthetic data, no network), at minimum:
- each rule/state fires on a hand-built series;
- **truncation invariance** (signal at date d identical with and without later bars);
- costs reduce returns; delay shifts trades by exactly N bars;
- config hash changes when any parameter changes;
- missing/NaN data → safe default (flat/cash).

Run: `cd stocksight && ../.venv/Scripts/python.exe -m unittest test_<slug> -v`.

## 5. Validate

Run the `/validate-strategy` skill on the new strategy and save the report next to the spec. Judge it
against the success criteria written in step 2 — not against criteria invented after seeing results.
If it fails, say so plainly. Changing rules after seeing results means a new revision (bump the version in
SPEC.md, note what changed and why), and the out-of-sample evidence is now weaker; say that too.

## 6. Hand-off summary

Tell the user: hypothesis, rules, key numbers vs benchmark, verdict, files created, and the next step
(usually: paper trade it for ≥ 3 months). Research only, not investment advice.
