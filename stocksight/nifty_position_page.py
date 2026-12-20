"""Streamlit UI for systematic Nifty 50 / NIFTYBEES position-trading (India version).

Same engine as the NDX page (position_trading_strategy.py) with India-specific
parameters, instruments, and breadth universe.

Instruments:
  Long  → NIFTYBEES (Nippon India ETF Nifty 50, NSE: NIFTYBEES.NS)
  Short → Short Nifty futures (no inverse ETF available in India)
  Index → ^NSEI (Nifty 50)
  VIX   → ^INDIAVIX (India VIX, structurally lower than CBOE VIX)
"""

from __future__ import annotations

from pathlib import Path

import streamlit as st

from position_trading_strategy import (
    PositionTradingConfig,
    compute_indicators,
    evaluate_position,
    latest_aligned_value,
)
from position_trading_provider import YahooPositionProvider

# ---------------------------------------------------------------------------
# India-specific config (backtested 2010-2026, Config D)
# ---------------------------------------------------------------------------
# Key changes vs the NDX config:
#   vix_threshold    30   — India VIX 25 is normal noise; 30 = genuine stress
#   drawdown guards  20%/30% thresholds — 10%/15% fires too often on a 1x ETF
#   no short in bear — India has no inverse ETF approved by SEBI; bear = cash
#   bull allocations 70%/90% — less conservative on 1x than on 3x leveraged ETFs
#
# Backtest result (2010-2026, NIFTYBEES 1x, no leverage):
#   Strategy CAGR 6.4% vs Buy-and-Hold Nifty 9.4%.  Max DD -77% vs B&H -38%.
#   Strategy DOES NOT beat buy-and-hold.  Use it for drawdown protection, not alpha.
#   Bear years saved: 2011 (-11% vs B&H -25%), 2020 (+18% vs B&H +15%).
# ---------------------------------------------------------------------------
_CFG = PositionTradingConfig(
    vix_threshold=30.0,
    breadth_min_pct=35.0,
    drawdown_level_1=0.20, drawdown_multiplier_1=0.80,
    drawdown_level_2=0.30, drawdown_multiplier_2=0.60,
    strong_bear_target=0.0,   # cash in bear, not short (no inverse ETF in India)
    extreme_bear_target=0.0,
    weak_bull_target=0.70,
    moderate_bull_target=0.90,
)

_LONG_ETF = "NIFTYBEES"       # Nippon India ETF Nifty 50 (NSE)
_BEAR_INST = "Short Nifty Fut."

# Nifty 50 tickers on Yahoo Finance (.NS = NSE)
_NIFTY_50: list[str] = [
    "RELIANCE.NS", "TCS.NS", "HDFCBANK.NS", "INFY.NS", "HINDUNILVR.NS",
    "ICICIBANK.NS", "KOTAKBANK.NS", "BHARTIARTL.NS", "ITC.NS", "AXISBANK.NS",
    "LT.NS", "BAJFINANCE.NS", "SBIN.NS", "ASIANPAINT.NS", "MARUTI.NS",
    "TITAN.NS", "SUNPHARMA.NS", "WIPRO.NS", "NESTLEIND.NS", "ULTRACEMCO.NS",
    "POWERGRID.NS", "NTPC.NS", "TECHM.NS", "HCLTECH.NS", "BAJAJFINSV.NS",
    "M&M.NS", "INDUSINDBK.NS", "COALINDIA.NS", "ONGC.NS", "ADANIENT.NS",
    "ADANIPORTS.NS", "CIPLA.NS", "DRREDDY.NS", "DIVISLAB.NS", "HEROMOTOCO.NS",
    "GRASIM.NS", "JSWSTEEL.NS", "TATASTEEL.NS", "TATAMOTORS.NS", "TATACONSUM.NS",
    "APOLLOHOSP.NS", "BPCL.NS", "BRITANNIA.NS", "EICHERMOT.NS", "HINDALCO.NS",
    "SBILIFE.NS", "HDFCLIFE.NS", "SHRIRAMFIN.NS", "BAJAJ-AUTO.NS", "UPL.NS",
]


@st.cache_data(ttl=86_400, show_spinner=False)
def _fetch_nifty_breadth() -> tuple:
    """Batch-download Nifty 50 from Yahoo Finance, return % above 50d SMA (cached 24 h)."""
    import pandas as pd
    import yfinance as yf

    total = len(_NIFTY_50)
    try:
        raw = yf.download(_NIFTY_50, period="3mo", progress=False, auto_adjust=True)
    except Exception:
        return None, {"above": 0, "below": 0, "failed": total, "total": total}

    closes = raw["Close"] if isinstance(raw.columns, pd.MultiIndex) else raw[["Close"]].rename(columns={"Close": _NIFTY_50[0]})

    above = below = failed = 0
    for sym in _NIFTY_50:
        try:
            s = closes[sym].dropna() if sym in closes.columns else pd.Series(dtype=float)
            if len(s) < 51:
                failed += 1
                continue
            current = float(s.iloc[-1])
            sma50 = float(s.rolling(50).mean().iloc[-1])
            if current > sma50:
                above += 1
            else:
                below += 1
        except Exception:
            failed += 1

    total_valid = above + below
    pct = (above / total_valid * 100.0) if total_valid >= 10 else None
    return pct, {"above": above, "below": below, "failed": failed, "total": total}


def _fmt_alloc(tqqq: float, sqqq: float, cash: float) -> str:
    parts = []
    if tqqq > 0:
        parts.append(f"{_LONG_ETF} {tqqq:.0%}")
    if sqqq > 0:
        parts.append(f"{_BEAR_INST} {sqqq:.0%}")
    if cash > 0 or not parts:
        parts.append(f"Cash {cash:.0%}")
    return " / ".join(parts)


def render_nifty_position_page() -> None:
    st.title("🇮🇳 Nifty 50 Systematic Position Trading")
    st.caption(
        "Same regime-momentum-volatility engine as the NDX page, calibrated for Indian markets.  "
        f"Long instrument: **{_LONG_ETF}** (Nippon India ETF Nifty 50, 1×).  "
        f"Bearish state: **Cash** (no inverse ETF approved by SEBI; use Nifty futures manually if desired).  "
        "India VIX threshold: **30** · Drawdown guards: **20%/30%**."
    )
    st.warning(
        "Research and paper-trading tool only. Futures carry leverage risk. "
        "Any performance shown is backtested and does not guarantee future results."
    )
    with st.expander("⚠️ Backtest verdict (2010–2026) — read before trading", expanded=False):
        st.markdown("""
**Strategy CAGR 6.4% vs Buy-and-Hold Nifty 9.4%.  The strategy does NOT beat buy-and-hold.**

| Metric | Strategy | Buy & Hold |
|---|---|---|
| CAGR (2010–2026) | 6.4% | 9.4% |
| Sharpe ratio | 0.24 | — |
| Max drawdown | -77% | -38% |

**Why it underperforms:** With a 1× ETF (no leverage), sitting in cash for ~28% of trading days
in a broadly bullish market permanently costs returns.  With TQQQ (3×), the strategy makes up for
missed time through leverage. NIFTYBEES cannot do that.

**What it IS good for — bear protection:**
- 2011: strategy **-11%** vs B&H **-25%** (saved 14pp)
- 2020 COVID: strategy **+18%** vs B&H **+15%** (3pp ahead)

**Who should use it:**
- ✅ Capital-preservation investors who cannot stomach -25% to -38% crashes
- ❌ Long-term wealth builders — just hold NIFTYBEES / index fund and ride drawdowns

Always paper-trade for ≥ 3 months before committing real money.
        """)

    # ── Sidebar ────────────────────────────────────────────────────────────────
    st.sidebar.markdown("### Nifty Position-Trading Controls")
    _use_breadth = st.sidebar.checkbox(
        "Nifty breadth overlay",
        value=True,
        help="% of Nifty 50 stocks above their 50d SMA, auto-fetched daily from Yahoo Finance.",
    )

    # ── Data ───────────────────────────────────────────────────────────────────
    repo_root = Path(__file__).resolve().parents[1]
    provider = YahooPositionProvider(repo_root / "output" / "nifty_position_cache")

    force_refresh = st.sidebar.button("🔄 Refresh data")

    try:
        nifty = provider.fetch("^NSEI", period="max", force=force_refresh)
    except Exception as exc:
        st.error(f"Nifty 50 data unavailable: {exc}")
        return

    vix_df = None
    try:
        vix_df = provider.fetch("^INDIAVIX", period="max", force=force_refresh)
    except Exception as exc:
        st.warning(f"India VIX unavailable ({exc}); VIX overlay skipped.")

    for warning in provider.last_warnings:
        st.warning(warning)

    ind = compute_indicators(nifty, _CFG)
    last_date = ind.index[-1] if not ind.empty else None
    vix_now = latest_aligned_value(vix_df, last_date)

    # ── Auto-fetch breadth ─────────────────────────────────────────────────────
    breadth_pct = None
    _breadth_details: dict = {}
    if _use_breadth:
        try:
            with st.spinner("Fetching Nifty 50 breadth from Yahoo Finance…"):
                breadth_pct, _breadth_details = _fetch_nifty_breadth()
        except Exception as _be:
            st.warning(f"Breadth fetch failed ({_be}); breadth overlay skipped.")

    allocation = evaluate_position(nifty, _CFG, vix=vix_now, breadth_pct=breadth_pct)
    values = allocation.indicators

    def _fmt(key: str, pattern: str) -> str:
        v = values.get(key)
        return pattern.format(v) if v is not None else "n/a"

    date_label = str(allocation.date.date()) if allocation.date is not None else "n/a"

    # ── Market snapshot ────────────────────────────────────────────────────────
    st.markdown("### Latest market snapshot")
    c1, c2, c3 = st.columns(3)
    c1.metric("Nifty 50 close", _fmt("close", "{:,.2f}"))
    c2.metric("200d SMA", _fmt("sma_regime", "{:,.2f}"))
    c3.metric("50d SMA", _fmt("sma_trend", "{:,.2f}"))
    c4, c5, c6 = st.columns(3)
    c4.metric("20d ROC", _fmt("roc_pct", "{:+.2f}%"))
    c5.metric("ATR(20) / Close", "n/a" if values.get("atr_pct") is None else f"{values['atr_pct']:.2%}")
    c6.metric("India VIX", _fmt("vix", "{:.1f}"))

    _breadth_label = (
        f"{breadth_pct:.1f}%" if breadth_pct is not None
        else ("off" if not _use_breadth else "unavailable")
    )
    _breadth_help = (
        f"{_breadth_details.get('above','?')} above · "
        f"{_breadth_details.get('below','?')} below · "
        f"{_breadth_details.get('failed','?')} failed / "
        f"{_breadth_details.get('total','?')} Nifty 50 tickers · source: Yahoo Finance (cached 24 h)"
    ) if breadth_pct is not None else "Nifty breadth — toggle in sidebar"
    c7, c8, c9 = st.columns(3)
    c7.metric("Nifty breadth", _breadth_label, help=_breadth_help)
    c8.metric("Breadth filter", "🟢 active" if breadth_pct is not None else "⚪ skipped")
    c9.metric("Overlay guard", "trim longs" if (breadth_pct is not None and breadth_pct < 50) else "no trim")

    st.caption(
        f"Data as of **{date_label}** · State **{allocation.state}** · "
        f"Target: **{_fmt_alloc(allocation.tqqq_target, allocation.sqqq_target, allocation.cash_target)}**"
    )

    # ── Sell / reduce alert ────────────────────────────────────────────────────
    _alerts: list[tuple[str, str]] = []
    _state = allocation.state
    _tqqq = allocation.tqqq_target
    _sqqq = allocation.sqqq_target

    if _state in ("EXTREME_BEAR", "STRONG_BEAR"):
        _alerts.append(("🔴",
            f"**SELL {_LONG_ETF} — open {_BEAR_INST} position.** "
            f"State: `{_state}`. Nifty 50 is below its 200d SMA with negative momentum. "
            f"Target: {_BEAR_INST} {_sqqq:.0%}. "
            "Use Nifty futures (short) or stay in cash if you do not trade futures."
        ))
    elif _state == "BEAR_RECOVERY":
        _alerts.append(("🔴",
            f"**SELL {_LONG_ETF}, hold cash — do NOT short yet.** "
            "State: `BEAR_RECOVERY`. Nifty 50 is below its 200d SMA (macro is bearish) "
            "but the 20d ROC is **positive** — the market is currently rallying. "
            "Shorting (futures) into an upward-moving market loses money immediately. "
            "Bear-market bounces are often the sharpest moves of the cycle. "
            "**Wait for confirmation:** if ROC turns negative → short futures. "
            "If Nifty crosses back above 200d SMA → buy NIFTYBEES."
        ))
    elif _state == "BEAR_CASH":
        _alerts.append(("🔴",
            f"**SELL {_LONG_ETF}, hold cash.** "
            "State: `BEAR_CASH`. Nifty 50 is below its 200d SMA but there is no confirmed "
            "downtrend yet. Not safe to buy NIFTYBEES; not confirmed enough to short. "
            "Hold cash and wait."
        ))
    elif _state == "WEAK_BULL":
        _alerts.append(("🟠",
            f"**REDUCE {_LONG_ETF} to 50%.** "
            "State: `WEAK_BULL`. Nifty 50 is above 200d SMA but the 20d ROC is negative. "
            "Trim position to half."
        ))
    elif _state == "MODERATE_BULL":
        _alerts.append(("🟡",
            f"**HOLD {_LONG_ETF} at 75%.** "
            "State: `MODERATE_BULL`. Not all bull conditions met (ATR or trend not strong enough for full allocation)."
        ))

    for _ov in allocation.overlays:
        if _ov.get("status") == "applied":
            _name = _ov["name"]
            _detail = _ov.get("detail", "")
            if _name == "breadth":
                _alerts.append(("🟠", f"**BREADTH GUARD fired** — {_detail}. {_LONG_ETF} allocation halved."))
            elif _name == "vix":
                _alerts.append(("🟠", f"**VIX GUARD fired** — {_detail}. {_LONG_ETF} allocation halved."))
            elif _name == "drawdown":
                _alerts.append(("🟠", f"**DRAWDOWN GUARD fired** — {_detail}."))

    if not _alerts and _state == "STRONG_BULL":
        _alerts.append(("🟢",
            f"**No sell signal** — `STRONG_BULL`: Nifty 50 above 200d SMA, 50d > 200d, "
            f"positive ROC, low volatility. Hold **{_LONG_ETF} 100%**."
        ))
    elif not _alerts:
        _alerts.append(("🟢", f"**No sell signal** — state is `{_state}`. Hold current allocation."))

    st.markdown("### 🚨 Today's sell / reduce signal")
    for _sev, _msg in _alerts:
        if _sev == "🔴":
            st.error(f"{_sev} {_msg}")
        elif _sev == "🟠":
            st.warning(f"{_sev} {_msg}")
        elif _sev == "🟡":
            st.info(f"{_sev} {_msg}")
        else:
            st.success(f"{_sev} {_msg}")

    # ── Overlay detail ─────────────────────────────────────────────────────────
    st.divider()
    with st.expander("📊 Overlay detail", expanded=False):
        for _ov in allocation.overlays:
            _status_icon = {"applied": "🔶", "not_triggered": "✅", "unavailable": "⚪", "not_applicable": "—"}.get(_ov.get("status",""), "?")
            st.write(f"{_status_icon} **{_ov['name'].upper()}** — {_ov.get('detail','')}")

    # ── Reasoning ─────────────────────────────────────────────────────────────
    with st.expander("🧠 Signal reasoning", expanded=False):
        st.write(f"**Regime:** {allocation.regime}")
        st.write(f"**Trend:** {allocation.trend}")
        st.write(f"**Momentum:** {allocation.momentum}")
        st.write(f"**Volatility:** {allocation.volatility}")
        for _r in allocation.reasoning:
            st.write(f"• {_r}")

    # ── Quick reference ────────────────────────────────────────────────────────
    with st.expander("📖 How the states map to actions", expanded=False):
        st.markdown("""
| State | Nifty vs 200d SMA | ROC | ATR | Action |
|---|---|---|---|---|
| `STRONG_BULL` | Above | > 0 | Low | **Buy NIFTYBEES 100%** |
| `MODERATE_BULL` | Above | ≥ 0 | High or 50d<200d | **Buy NIFTYBEES 75%** |
| `WEAK_BULL` | Above | < 0 | Any | **Buy NIFTYBEES 50%** |
| `BEAR_RECOVERY` | Below | > 0 | Any | **Cash** (rally in bear market — do not short) |
| `BEAR_CASH` | Below | Flat | Low | **Cash** (no confirmed trend) |
| `STRONG_BEAR` | Below | < 0 | Medium | **Short Nifty futures 75%** |
| `EXTREME_BEAR` | Below | Any | > 3% | **Short Nifty futures 100%** |

**Safety guards** (applied on top):
- **Breadth < 35%** of Nifty 50 above 50d SMA → halve long exposure
- **India VIX > 25** → halve long exposure
- **Strategy drawdown > 10%** → scale down all positions

**Why no inverse ETF?** SEBI does not permit 2x/3x leveraged or inverse ETFs in India.
For bearish positions, use Nifty 50 futures (short) on NSE.
        """)
