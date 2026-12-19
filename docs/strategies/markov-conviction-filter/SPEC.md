# Markov Regime Screener — Zone of Conviction Filter
**SPEC v1 · 2026-12-19**

## Problem

The Markov screener classifies regime from 20-day rolling returns. A stock can show
`current_state = "Bull"` and a positive signal during a **bear-market bounce** — the
local momentum is real but the macro trend is broken. These signals have high failure
rates because the broader trend reasserts downward once the bounce exhausts.

The Zone of Conviction filter enforces that Bull signals only surface from stocks that
are also in a **confirmed macro uptrend**: price above its long-term average, and the
short-term average trending up through it.

---

## Economic Hypothesis

A large sustained rally (40%+) is statistically impossible without price holding above
both the 50-day and 250-day moving averages for most of its duration. Stocks meeting
this condition have institutional sponsorship and are not fighting their primary trend.
Combining the Markov P(Bull)−P(Bear) signal with this structural filter should raise
the signal-to-noise ratio by eliminating bounce signals in structurally broken stocks.

---

## Exact Rule (pre-registered)

A ticker **passes** the Zone of Conviction filter if and only if **all three** hold
simultaneously, evaluated on the **close of the most recent complete trading day**:

1. `close > SMA_250` — price above the 250-day simple moving average
2. `SMA_50 > SMA_250` — 50-day MA trending above 250-day MA (the "golden alignment")
3. Sufficient history: at least **300 calendar trading bars** available after dropna

If any condition fails and `ma_conviction_filter=True`, the ticker is **excluded**
from results (return `None` from `_analyze_from_closes`). The filter is **opt-in**:
default is `False` and existing behaviour is unchanged.

---

## Parameters

| Parameter | Type | Default | Description |
|---|---|---|---|
| `ma_conviction_filter` | `bool` | `False` | Enable/disable the filter |
| `ma_fast` | `int` | `50` | Fast MA window (days) |
| `ma_slow` | `int` | `200` | Slow MA window (days) — matches institutional 200d convention |

Added to `MarkovRegimeFilters`. Both MA windows are configurable to allow
sensitivity testing (e.g. `ma_slow=250` for a full trading-year filter).

---

## Output Fields Added to `MarkovRegimeResult`

| Field | Type | Description |
|---|---|---|
| `conviction_zone` | `bool` | True if all three conditions pass |
| `sma_fast` | `float` | SMA_50 value on last bar (0.0 if insufficient history) |
| `sma_slow` | `float` | SMA_250 value on last bar (0.0 if insufficient history) |
| `conviction_detail` | `str` | Human-readable explanation of pass/fail |

These fields are **always populated**, whether the filter is on or off. When the
filter is off, `conviction_zone` reflects the structural state without filtering on it.
This lets the UI show the conviction status as an informational column even when users
browse with the filter disabled.

---

## Implementation Plan

### 1. `MarkovRegimeFilters` — add 3 fields
```python
ma_conviction_filter: bool = False
ma_fast: int = 50
ma_slow: int = 250
```

### 2. `MarkovRegimeResult` — add 4 fields
```python
conviction_zone: bool = False
sma_fast: float = 0.0
sma_slow: float = 0.0
conviction_detail: str = ""
```

### 3. `_conviction_zone()` — new pure function
```python
def _conviction_zone(closes: pd.Series, flt: MarkovRegimeFilters
) -> tuple[bool, float, float, str]:
    """
    Returns (passes, sma_fast, sma_slow, detail).
    Requires >= ma_slow bars; returns (False, 0, 0, reason) if not.
    No side effects. Uses only closes[:] — no future data.
    """
```
Computed from the **same `closes` series** already passed into `_analyze_from_closes`.
SMA computed with `closes.rolling(window).mean()` — standard, causal, no lookahead.

### 4. `_analyze_from_closes()` — gate on conviction
After computing `signal_1d` / `signal_nd` and before the existing `signal_side` filter:
```python
passes, sma_fast, sma_slow, detail = _conviction_zone(closes, flt)
if flt.ma_conviction_filter and not passes:
    return None
```
Then set the new result fields regardless of filter state.

### 5. No change to `scan_markov_regime`, `analyze_ticker_markov`, or the UI
The UI will pick up `conviction_zone` as a new column automatically — the page
renders result fields as a table. Any UI changes (filter toggle, column highlight)
are out of scope for this implementation; that is a separate UI task.

---

## Success Criteria (pre-registered; must all pass before commit)

| # | Criterion | How verified |
|---|---|---|
| S1 | Filter off → identical results to today's baseline for the same inputs | Unit test: same closes, `ma_conviction_filter=False` → same signal as without field |
| S2 | Filter on → no Bull result where `close < SMA_250` | Unit test: synthetic closes trending down through SMA_250 |
| S3 | Filter on → no Bull result where `SMA_50 < SMA_250` | Unit test: price above SMA_250 but fast < slow (death cross) |
| S4 | Insufficient history → excluded when filter on | Unit test: 150-bar series, filter on → None |
| S5 | `conviction_zone` field populated correctly when filter off | Unit test: check field value matches manual computation |
| S6 | `sma_fast` and `sma_slow` match `closes.rolling(N).mean().iloc[-1]` | Unit test: direct comparison to pandas rolling result |
| S7 | No lookahead: truncating the series by 1 bar changes both SMA values | Unit test: compare full vs. `closes[:-1]` |
| S8 | Existing 94 tests continue to pass | Run full test suite |

---

## What This Filter Does NOT Do

- It does **not** change the Markov model, state labels, transition matrix, or signals.
- It does **not** apply to `signal_side="short"` — a Bear signal in a conviction zone
  stock is still valid (the stock is breaking down). Only Bull signals benefit.
  *(Implementation note: apply conviction filter only when `sig_use > 0` or leave
  as a simple gate; decision deferred to implementation — either is defensible.)*
- It does **not** guarantee forward returns. Structural filters reduce noise;
  they do not eliminate losing trades.

---

## Open Questions (resolve before implementation)

1. **Bear-side behaviour**: Filter applies only to Bull signals (`sig_use > 0`).
   Bear signals in broken stocks are more valid, not less. **Decided: Bull-only.**

2. **250 vs 200**: Default is `ma_slow=200` (institutional convention, matches the
   NDX position strategy). **Decided: 200d default.**

---

*This is research, not investment advice. Backtests overstate live results.*
