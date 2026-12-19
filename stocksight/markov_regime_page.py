"""Streamlit page — Markov Regime screener (Hedge Fund Method)."""

from __future__ import annotations

from datetime import datetime

import streamlit as st

from markov_regime import (
    META,
    MARKETS,
    MarkovRegimeFilters,
    analyze_ticker_markov,
    scan_markov_regime,
    universe_options,
)
from markov_regime_ui import (
    markov_regime_header,
    markov_regime_table,
    render_education_panels,
    render_matrix_detail,
    results_to_dataframe,
)
from scan_history_store import append_scan_record
from ui_components import (
    inject_css,
    page_audience_note,
    render_watchlist_panel,
    safe_set_page_config,
)

try:
    from intraday import MARKET_LABEL
except ImportError:
    from .intraday import MARKET_LABEL  # type: ignore[no-redef]


def render_markov_regime_page() -> None:
    safe_set_page_config(
        page_title=f"{META['nav_title']} | StockSight",
        page_icon=META["emoji"],
        layout="wide",
    )
    inject_css()
    markov_regime_header()
    page_audience_note(META["audience"], META["purpose"])
    render_education_panels()
    render_watchlist_panel("markov_wl")

    key = "markov"
    session_results = f"{key}_results"
    session_at = f"{key}_at"

    with st.container(border=True):
        c1, c2, c3 = st.columns([1.0, 1.0, 1.05])
        with c1:
            st.markdown("#### Universe")
            market = st.radio(
                "Market",
                MARKETS,
                format_func=lambda m: MARKET_LABEL.get(m, m),
                horizontal=True,
                key=f"{key}_market",
            )
            uni_opts = universe_options(market)
            universe = st.selectbox("Universe", uni_opts, key=f"{key}_universe")
        with c2:
            st.markdown("#### State thresholds")
            lookback = st.slider("Lookback days", 10, 40, 20, key=f"{key}_lb")
            bull_thr = st.slider("Bull state: 20d return ≥ %", 2.0, 12.0, 5.0, 0.5, key=f"{key}_bull")
            bear_thr = st.slider("Bear state: 20d return ≤ %", -12.0, -2.0, -5.0, 0.5, key=f"{key}_bear")
        with c3:
            st.markdown("#### Signal filters")
            forecast_days = st.selectbox(
                "Forecast horizon (matrix power)",
                [1, 2, 3, 5],
                format_func=lambda d: f"{d}-day (P^{d})",
                key=f"{key}_horizon",
            )
            min_signal = st.slider("Min |signal| (Bull − Bear)", 0.0, 0.50, 0.05, 0.05, key=f"{key}_minsig")
            signal_side = st.radio(
                "Side",
                ("long", "short", "any"),
                format_func=lambda s: {"long": "Long bias", "short": "Short / avoid", "any": "Any strong"}[s],
                horizontal=True,
                key=f"{key}_side",
            )
            require_hmm = st.checkbox("Require HMM agreement", value=False, key=f"{key}_hmm")
            st.divider()
            st.markdown("**Zone of Conviction**")
            ma_conviction = st.checkbox(
                "Only show Bull signals above 200d MA (SMA₅₀ > SMA₂₀₀)",
                value=False,
                key=f"{key}_conviction",
                help="Filters out Bull signals where price or the 50d MA is below the 200d MA. Bear signals are unaffected.",
            )

    with st.expander("Risk plan (sizing, ATR stop and reversal warnings)", expanded=True):
        st.caption("Sizing is capped by both the planned loss at the stop and the maximum allocation. It is educational, not an order ticket.")
        r1, r2, r3, r4 = st.columns(4)
        with r1:
            account_value = st.number_input("Account value", min_value=100.0, value=5000.0, step=100.0, key=f"{key}_account")
        with r2:
            risk_per_trade = st.slider("Risk per trade %", 0.25, 2.0, 1.0, 0.25, key=f"{key}_risk")
        with r3:
            max_position = st.slider("Max position %", 5.0, 30.0, 20.0, 1.0, key=f"{key}_maxpos")
        with r4:
            atr_multiple = st.slider("ATR stop multiple", 1.5, 3.5, 2.5, 0.25, key=f"{key}_atr")

    flt = MarkovRegimeFilters(
        lookback_days=int(lookback),
        bull_threshold_pct=float(bull_thr),
        bear_threshold_pct=float(bear_thr),
        forecast_days=int(forecast_days),
        min_signal=float(min_signal),
        require_hmm_agree=bool(require_hmm),
        signal_side=str(signal_side),
        account_value=float(account_value),
        risk_per_trade_pct=float(risk_per_trade),
        max_position_pct=float(max_position),
        atr_stop_multiple=float(atr_multiple),
        ma_conviction_filter=bool(ma_conviction),
    )

    if st.button(f"🎲 RUN {META['nav_title'].upper()} SCAN", type="primary", key=f"{key}_run"):
        prog = st.progress(0, text="Starting Markov scan…")

        def _cb(i: int, total: int, sym: str) -> None:
            prog.progress(
                min(99, int(100 * i / max(total, 1))),
                text=f"Markov: {sym} ({i}/{total})",
            )

        results, stats = scan_markov_regime(
            universe,
            market=market,
            filters=flt,
            progress_cb=_cb,
        )
        prog.progress(100, text="Scan complete")
        st.session_state[session_results] = results
        st.session_state[f"{key}_stats"] = stats
        st.session_state[session_at] = datetime.now().strftime("%d %b %Y %H:%M:%S")
        append_scan_record(
            "markov_regime",
            universe,
            [r.raw_ticker for r in results],
            meta={"market": market, "forecast_days": forecast_days},
        )

    results = st.session_state.get(session_results, [])
    stats = st.session_state.get(f"{key}_stats")
    scan_at = st.session_state.get(session_at)

    if stats:
        st.caption(
            f"Scanned **{stats.tickers_scanned}** · matched **{stats.tickers_matched}** · "
            f"no data **{stats.no_data}** · {stats.scan_elapsed_sec:.1f}s"
            + (f" · last run {scan_at}" if scan_at else "")
        )

    if not results:
        st.info("Run a scan to see Markov regime signals.")
        return

    df = results_to_dataframe(results)
    picked = markov_regime_table(df, key_prefix=key)

    with st.expander("🔬 Single-ticker deep dive (matrix + forecasts)", expanded=False):
        tickers = [r.ticker for r in results]
        pick = st.selectbox("Ticker", tickers, key=f"{key}_deep")
        raw = next((r.raw_ticker for r in results if r.ticker == pick), None)
        if raw:
            deep = analyze_ticker_markov(raw, flt, include_walk_forward=True)
            if deep:
                render_matrix_detail(deep)

    _render_etoro_panel(results, market, key)

    st.caption("⚠️ Educational quant framework only — not financial advice. Walk-forward acc is historical, not a guarantee.")


def _render_etoro_panel(results: list, market: str, key: str) -> None:
    """Send Eligible long ideas to eToro as market orders with the screener's ATR stop."""
    import pandas as pd

    try:
        from etoro_client import EtoroClient, EtoroError, describe_status
        from markov_etoro import build_order_plans, fetch_open_positions, held_symbols, place_plans
    except ImportError:
        from .etoro_client import EtoroClient, EtoroError, describe_status  # type: ignore[no-redef]
        from .markov_etoro import build_order_plans, fetch_open_positions, held_symbols, place_plans  # type: ignore[no-redef]

    with st.expander("🌍 Trade these signals on eToro", expanded=False):
        if str(market).upper() != "US":
            st.info("eToro lists US shares, not NSE/BSE. Switch **Market** to 🇺🇸 US and rescan to trade signals on eToro.")
            return
        if "etoro_client" not in st.session_state:
            st.session_state["etoro_client"] = EtoroClient()
        client = st.session_state["etoro_client"]
        s = client.settings
        if not s.configured:
            st.info("eToro keys are not configured — see the **eToro Trading** page for setup.")
            return
        (st.warning if s.is_real else st.caption)(
            f"Account: **{'REAL — real money' if s.is_real else 'DEMO'}** · per-order cap ${s.max_order_usd:,.0f} "
            "· every order passes the StockSight risk gate. Long only; stop-loss = screener ATR stop."
        )
        st.caption("This Markov rule set has not passed /validate-strategy yet — treat live orders as experiments and keep sizes small.")

        # ── Open positions + exit alerts ──────────────────────────────────────
        st.markdown("#### 📋 My open positions & exit alerts")
        pos_cache_key = f"{key}_open_positions"
        col_src, col_spread, col_refresh = st.columns([3, 2, 1])
        with col_src:
            use_etoro_data = st.radio(
                "Price data for Markov regime",
                ("Yahoo Finance", "eToro candles"),
                horizontal=True,
                key=f"{key}_pos_datasrc",
                help=(
                    "Yahoo Finance: standard adjusted daily closes (up to 10 years).\n"
                    "eToro candles: eToro's own prices (~4 years, same source as your fills — "
                    "useful to verify the regime signal is consistent with what eToro showed at entry)."
                ),
            ) == "eToro candles"
        with col_spread:
            default_spread = st.number_input(
                "Default spread % (if live rate unavailable)",
                min_value=0.01, max_value=2.0, value=0.15, step=0.01,
                key=f"{key}_spread_pct",
                help=(
                    "eToro earns on the bid-ask spread, not a commission. "
                    "Live spread is computed from bid/ask when available. "
                    "This fallback is used when the rate API returns no bid/ask. "
                    "Typical US large-caps: 0.09%–0.15%. Smaller stocks: up to 0.75%."
                ),
            )
        with col_refresh:
            st.write("")   # vertical align
            refresh_pos = st.button("🔄 Refresh", key=f"{key}_refresh_pos")
        src_key = f"{key}_pos_src_flag"
        spread_key = f"{key}_pos_spread_flag"
        src_changed    = st.session_state.get(src_key)     != use_etoro_data
        spread_changed = st.session_state.get(spread_key)  != default_spread
        st.session_state[src_key]     = use_etoro_data
        st.session_state[spread_key]  = default_spread

        if refresh_pos or pos_cache_key not in st.session_state or src_changed or spread_changed:
            src_label = "eToro candles" if use_etoro_data else "Yahoo Finance"
            with st.spinner(f"Fetching open positions (prices: {src_label})…"):
                try:
                    open_pos = fetch_open_positions(
                        client,
                        use_etoro_data=use_etoro_data,
                        default_spread_pct=float(default_spread),
                    )
                    st.session_state[pos_cache_key] = open_pos
                except Exception as exc:
                    st.warning(f"Could not fetch positions: {exc}")
                    open_pos = []
        else:
            open_pos = st.session_state.get(pos_cache_key, [])

        if not open_pos:
            st.caption("No open long positions found on eToro.")
        else:
            _STATUS_ICON = {
                "TAKE_PROFIT": "🎯",
                "CUT_LOSS":    "🛑",
                "REGIME_EXIT": "📉",
                "HOLD":        "⏳",
                "UNKNOWN":     "❓",
            }
            pos_rows = []
            for p in open_pos:
                icon = _STATUS_ICON.get(p.exit_status, "❓")
                spread_src = f"{p.spread_pct:.3f}% (live)" if p.bid > 0 and p.ask > 0 else f"{p.spread_pct:.3f}% (default)"
                pos_rows.append({
                    "Status":        f"{icon} {p.exit_status.replace('_', ' ')}",
                    "Symbol":        p.symbol,
                    "Entry":         p.entry_price,
                    "Bid":           p.bid if p.bid > 0 else None,
                    "Ask":           p.ask if p.ask > 0 else None,
                    "Spread":        spread_src,
                    "P&L % (gross)": p.pnl_pct,
                    "P&L % (net)":   p.net_pnl_pct,
                    "Markov state":  p.markov_state,
                    "Stop":          p.stop_loss if p.stop_loss > 0 else "—",
                    "Exit plan":     p.exit_plan or "—",
                    "Amount $":      p.amount_usd,
                })
            pos_df = pd.DataFrame(pos_rows)
            st.dataframe(
                pos_df,
                hide_index=True,
                use_container_width=True,
                column_config={
                    "Status":          st.column_config.TextColumn(width="medium"),
                    "Entry":           st.column_config.NumberColumn(format="%.2f"),
                    "Bid":             st.column_config.NumberColumn(format="%.2f"),
                    "Ask":             st.column_config.NumberColumn(format="%.2f"),
                    "Spread":          st.column_config.TextColumn(width="small",
                                           help="Round-trip cost: (ask−bid)/mid. Live when eToro returns bid/ask, else the default above."),
                    "P&L % (gross)":   st.column_config.NumberColumn(format="%+.2f%%",
                                           help="Price move from your entry to current mid price."),
                    "P&L % (net)":     st.column_config.NumberColumn(format="%+.2f%%",
                                           help="Gross P&L minus the spread cost — what you actually pocket if you sell now."),
                    "Stop":            st.column_config.TextColumn(width="small"),
                    "Exit plan":       st.column_config.TextColumn(width="large",
                                           help="SELL = +3% net target (gross target raised by spread) · CUT = ATR stop · EXIT by date = time-stop · EXIT if Bear = regime flip"),
                    "Amount $":        st.column_config.NumberColumn(format="$%.2f"),
                },
            )
            action_needed = [p for p in open_pos if p.exit_status != "HOLD"]
            if action_needed:
                st.warning(f"⚠️ {len(action_needed)} position(s) need action: "
                           + ", ".join(f"{p.symbol} ({p.exit_status})" for p in action_needed))

        st.divider()
        st.markdown("#### 🚀 New signals from this scan")


        c1, c2, c3, c4 = st.columns(4)
        max_amt = c1.number_input("Max $ per order", min_value=10.0, value=min(50.0, s.max_order_usd),
                                  max_value=float(s.max_order_usd), step=10.0, key=f"{key}_etoro_max")
        include_caution = c2.checkbox("Include ⚠️ Caution rows", value=False, key=f"{key}_etoro_caution")
        use_tp = c3.checkbox("Take-profit at 2R", value=True, key=f"{key}_etoro_tp")
        skip_held = c4.checkbox("Skip symbols I already hold", value=True, key=f"{key}_etoro_skipheld")

        held: set[str] = set()
        if skip_held:
            cache_key = f"{key}_etoro_held"
            if cache_key not in st.session_state:
                try:
                    from markov_etoro import etoro_symbol
                except ImportError:
                    from .markov_etoro import etoro_symbol  # type: ignore[no-redef]
                syms = [etoro_symbol(r.raw_ticker) for r in results if (r.risk_status or "").startswith(("Eligible", "Caution"))]
                try:
                    st.session_state[cache_key] = held_symbols(client, syms)
                except EtoroError as exc:
                    st.warning(f"Could not read eToro positions: {exc}")
                    st.session_state[cache_key] = set()
            held = st.session_state[cache_key]

        plans = build_order_plans(results, market=market, max_amount_usd=float(max_amt), include_caution=include_caution,
                                  use_take_profit=use_tp, held_symbols=held)
        if not plans:
            st.info("No ✅ Eligible long signals in this scan. Nothing to send.")
            return

        table = pd.DataFrame([{
            "Send": p.ready, "Symbol": p.symbol, "Decision": p.decision, "Signal": p.signal,
            "Last price": p.last_price, "Stop": p.stop, "Take-profit": p.take_profit,
            "Amount $": p.amount_usd, "Skip reason": p.skip_reason or "—",
        } for p in plans])
        edited = st.data_editor(
            table, hide_index=True, use_container_width=True, key=f"{key}_etoro_table",
            disabled=[c for c in table.columns if c != "Send"],
            column_config={"Send": st.column_config.CheckboxColumn(help="Untick to leave this symbol out")},
        )
        chosen = [p for p, send in zip(plans, edited["Send"].tolist()) if send and p.ready]
        total = sum(p.amount_usd for p in chosen)
        st.caption(f"{len(chosen)} order(s) selected · ${total:,.2f} total")

        confirm = True
        if s.is_real:
            confirm = st.checkbox(f"I understand this sends {len(chosen)} REAL-money order(s)", key=f"{key}_etoro_confirm")
        b1, b2 = st.columns(2)
        preview = b1.button("🔍 Preview orders (nothing sent)", key=f"{key}_etoro_preview", disabled=not chosen)
        place = b2.button("🚀 Place selected orders", type="primary", key=f"{key}_etoro_place",
                          disabled=not chosen or not confirm)
        if not (preview or place):
            return
        with st.spinner("Contacting eToro…"):
            outcomes = place_plans(client, chosen, dry_run=not place)
        for plan, res in outcomes:
            (st.success if res.ok else st.error)(f"{plan.symbol}: {res.message}")
            if place and res.ok and res.order_id:
                try:
                    info = client.wait_for_order(int(res.order_id), timeout=15)
                    st.caption(f"↳ {plan.symbol} order {res.order_id}: {describe_status(info)}")
                except EtoroError as exc:
                    st.caption(f"↳ {plan.symbol}: sent, status lookup failed ({exc})")
        if place:
            st.session_state.pop(f"{key}_etoro_held", None)
            st.session_state.pop("etoro_positions", None)
