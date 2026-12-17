"""Streamlit UI for the systematic NDX / TQQQ / SQQQ position-trading system (v2.0 rules)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pandas as pd
import streamlit as st

from position_trading_execution import ExecutionConfig, validate_execution_config
from position_trading_paper import account_summary, default_account_path, load_account
from position_trading_provider import PolygonPositionProvider, YahooPositionProvider
from position_trading_screener import run_position_command
from position_trading_strategy import (
    PositionTradingConfig,
    compute_indicators,
    evaluate_position,
    latest_aligned_value,
)


_SECTION_SIGNAL = "🎯 Signal & Dry-Run Screener"
_SECTION_BACKTEST = "📈 Dry-Run Backtest (±3x Proxy)"
_SECTION_REAL_ETF = "🧪 Real-ETF Validation"
_SECTION_PAPER = "📝 Paper Account"
_SECTIONS = (_SECTION_SIGNAL, _SECTION_BACKTEST, _SECTION_REAL_ETF, _SECTION_PAPER)

_ACTION_SPECS = (
    {
        "id": "refresh",
        "label": "🔄 Refresh daily data",
        "help": "Bypass the 12-hour CSV cache and re-download the latest ^NDX and ^VIX daily bars from Yahoo Finance.",
        "description": "Downloads fresh `^NDX` & `^VIX` closes into the local 12h cache and updates today's signal. Does not touch the paper ledger.",
    },
    {
        "id": "screener",
        "label": "🎯 Run dry-run screener",
        "help": "Evaluate the latest close via CLI, fetch current TQQQ/SQQQ prices, and compute rebalance share deltas (no orders placed).",
        "description": "Runs the CLI on the latest close, fetches live `TQQQ`/`SQQQ` prices, and calculates share deltas to rebalance (read-only).",
    },
    {
        "id": "backtest",
        "label": "📈 Run dry-run backtest",
        "help": "Simulate v2.0 rules across full ^NDX history using ±3x daily return proxies, next-close execution, and 15 bps costs.",
        "description": "Simulates full `^NDX` history with `±3×` daily proxies, next-close fills, 15 bps trade cost, VIX & drawdown overlays.",
    },
    {
        "id": "real_etf",
        "label": "🧪 Run real-ETF validation",
        "help": "Backtest using actual TQQQ and SQQQ history (Yahoo or Polygon) and compare against the ±3x proxy over the same window.",
        "description": "Backtests on actual `TQQQ`/`SQQQ` prices (Yahoo/Polygon), compares vs `±3×` proxy over the same dates, and checks tracking error.",
    },
    {
        "id": "paper",
        "label": "📝 Step paper account",
        "help": "Advance the local JSON paper ledger (account.json) by one step to the latest close using actual ETF closes.",
        "description": "Advances the local paper ledger (`$100k` initial cash) to the latest close at real ETF prices. No-op if already current.",
    },
)


def _safe_import_ui_helpers():
    try:
        from ui_components import inject_css, page_audience_note, safe_set_page_config
        return inject_css, page_audience_note, safe_set_page_config
    except ImportError:
        from .ui_components import inject_css, page_audience_note, safe_set_page_config
        return inject_css, page_audience_note, safe_set_page_config


def _render_backtest(backtest: dict, proxy: dict | None = None, validation: dict | None = None) -> None:
    k1, k2, k3, k4 = st.columns(4)
    k1.metric("CAGR", f"{float(backtest.get('cagr', 0.0)):.2%}")
    k2.metric("Volatility", f"{float(backtest.get('volatility', 0.0)):.2%}")
    k3.metric("Sharpe", f"{float(backtest.get('sharpe', 0.0)):.2f}")
    k4.metric("Max drawdown", f"{float(backtest.get('max_drawdown', 0.0)):.2%}")
    b1, b2, b3, b4 = st.columns(4)
    b1.metric("NDX buy & hold CAGR", f"{float(backtest.get('benchmark_ndx_cagr', 0.0)):.2%}")
    b2.metric("NDX buy & hold max DD", f"{float(backtest.get('benchmark_ndx_max_drawdown', 0.0)):.2%}")
    b3.metric("Trades / week", f"{float(backtest.get('trades_per_week', 0.0)):.2f}")
    b4.metric("TQQQ buy & hold max DD", f"{float(backtest.get('tqqq_buy_hold_max_drawdown', 0.0)):.2%}")
    st.caption(
        f"{backtest.get('start')} → {backtest.get('end')} · parameter revision `{backtest.get('parameter_hash')}` · "
        f"{backtest.get('real_etf_days', 0)} position-days on real ETF returns, "
        f"{backtest.get('proxy_fallback_days', 0)} on the ±3x proxy"
    )

    if proxy:
        st.markdown("**Real ETFs vs ±3x proxy (same window)**")
        rows = []
        for label, key, fmt in (
            ("CAGR", "cagr", "{:.2%}"), ("Max drawdown", "max_drawdown", "{:.2%}"),
            ("Sharpe", "sharpe", "{:.2f}"), ("Final equity", "final_equity", "{:,.0f}"),
        ):
            rows.append({"Metric": label, "Real ETFs": fmt.format(backtest.get(key, 0.0)),
                         "Proxy": fmt.format(proxy.get(key, 0.0))})
        st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)
    if validation:
        st.markdown(f"**Data validation** · source `{validation.get('etf_source')}`")
        rows = []
        for label, key in (("TQQQ vs +3x NDX", "tqqq_vs_3x_proxy"), ("SQQQ vs -3x NDX", "sqqq_vs_minus3x_proxy")):
            comp = validation.get(key) or {}
            rows.append({
                "Comparison": label,
                "Days": comp.get("common_days"),
                "Daily corr": f"{comp.get('daily_return_correlation', 0.0):.4f}",
                "Mean |daily error|": f"{comp.get('mean_abs_daily_error', 0.0):.3%}",
                "Real total return": f"{comp.get('real_total_return', 0.0):,.1%}",
                "Proxy total return": f"{comp.get('proxy_total_return', 0.0):,.1%}",
            })
        st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)

    annual = backtest.get("annual_returns") or {}
    if annual:
        st.markdown("**Calendar-year returns**")
        st.dataframe(
            pd.DataFrame({"Year": list(annual.keys()), "Return": [f"{v:.1%}" for v in annual.values()]}),
            use_container_width=True, hide_index=True,
        )
    left, right = st.columns(2)
    with left:
        st.markdown("**Days per state**")
        st.dataframe(pd.DataFrame(list((backtest.get("state_days") or {}).items()), columns=["State", "Days"]),
                     use_container_width=True, hide_index=True)
    with right:
        st.markdown("**Overlay days**")
        st.dataframe(pd.DataFrame(list((backtest.get("overlay_days") or {}).items()), columns=["Overlay", "Days"]),
                     use_container_width=True, hide_index=True)
    st.info("\n".join(f"- {item}" for item in backtest.get("assumptions", [])))


def _pct(value) -> str:
    return f"{float(value):.1%}" if value is not None else "n/a"


def _render_analytics(analytics: dict | None) -> None:
    if not analytics or not analytics.get("available"):
        st.caption("Research diagnostics unavailable for this run.")
        return
    st.markdown("### Research diagnostics")
    st.caption(
        "Descriptive only: the rules have fixed parameters and nothing was fitted, so the 'later period' "
        "is the later part of the history, not a held-out fit."
    )

    dd = analytics.get("drawdowns") or {}
    st.markdown("**Deepest drawdowns**")
    rows = [{
        "Peak": e["peak_date"], "Trough": e["trough_date"],
        "Recovered": e["recovery_date"] or "still open",
        "Depth": _pct(e["depth"]), "Bars peak→trough": e["bars_peak_to_trough"],
        "Bars peak→recovery/end": e["bars_peak_to_recovery"],
    } for e in dd.get("episodes", [])]
    if rows:
        st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)
    open_ep = dd.get("open_episode")
    if open_ep:
        st.warning(
            f"Open drawdown: peak {open_ep['peak_date']}, trough {open_ep['trough_date']} "
            f"({_pct(open_ep['depth'])}), not yet recovered."
        )

    roll = analytics.get("rolling_windows") or {}
    if roll.get("available"):
        summary = roll["summary"]
        st.markdown(f"**Stability across {roll['window_months']}-month windows (step {roll['step_months']} months)**")
        r1, r2, r3, r4 = st.columns(4)
        r1.metric("Windows", summary["windows"])
        r2.metric("Profitable", _pct(summary["pct_positive"]))
        r3.metric("Beat NDX buy & hold", _pct(summary["pct_beating_benchmark"]))
        r4.metric("Worst window CAGR", _pct(summary["worst_cagr"]))
        with st.expander("All windows"):
            st.dataframe(pd.DataFrame([{
                "Start": w["start"], "End": w["end"], "Strategy": _pct(w["total_return"]),
                "NDX": _pct(w["benchmark_total_return"]), "Max DD": _pct(w["max_drawdown"]),
                "Beat NDX": "yes" if w["beat_benchmark"] else "no",
            } for w in roll["windows"]]), use_container_width=True, hide_index=True)

    split = analytics.get("period_split") or {}
    if split.get("available"):
        st.markdown("**Earlier vs later period**")
        rows = []
        for label in ("earlier", "later"):
            mine, bench = split[label]["strategy"], split[label]["benchmark"]
            rows.append({
                "Period": f"{label.title()} ({mine['start']} → {mine['end']})",
                "Strategy CAGR": _pct(mine["cagr"]), "NDX CAGR": _pct(bench["cagr"]),
                "Strategy Sharpe": f"{mine['sharpe']:.2f}", "Strategy max DD": _pct(mine["max_drawdown"]),
            })
        st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)

    decay = analytics.get("decay") or {}
    if decay.get("available"):
        message = (
            f"Recent {decay['recent_days']}-day Sharpe {decay['recent_sharpe']:.2f} vs baseline "
            f"{decay['baseline_sharpe']:.2f} (flag if more than {decay['sharpe_drop_threshold']:.1f} lower)."
        )
        (st.error if decay["status"] == "flagged" else st.success)(f"Strategy decay: {decay['status']}. {message}")
    elif decay.get("status") == "insufficient_data":
        st.caption("Decay check needs more history.")


def _render_paper_account(account: dict | None, last_step: dict | None = None) -> None:
    if not account:
        st.caption("No paper account yet. Click **Step paper account** to start one (local ledger, no broker).")
        return
    summary = account_summary(account)
    p1, p2, p3 = st.columns(3)
    p1.metric("NAV", f"{summary['nav']:,.0f}", f"{summary['total_return']:+.2%}")
    p2.metric("Cash", f"{summary['cash']:,.0f}")
    p3.metric("TQQQ / SQQQ shares", f"{summary['shares']['TQQQ']:,} / {summary['shares']['SQQQ']:,}")
    p4, p5, _ = st.columns(3)
    p4.metric("Drawdown from peak", f"{summary['current_drawdown']:.2%}")
    p5.metric("Drawdown protection", f"x{summary['drawdown_level']:.2f}")
    st.caption(f"Last step {summary['last_date']} · {summary['steps']} steps · fills assume near-close execution")
    history = account.get("history") or []
    if len(history) >= 2:
        st.line_chart(pd.DataFrame({"NAV": [h["nav"] for h in history]}, index=[h["date"] for h in history]))
    if history:
        with st.expander("Ledger history"):
            st.dataframe(pd.DataFrame([{
                "Date": h["date"], "State": h["state"], "NAV": round(h["nav"], 2),
                "TQQQ": h["shares"]["TQQQ"], "SQQQ": h["shares"]["SQQQ"],
                "DD level": h["drawdown_level"], "Turnover": round(h["turnover"], 2),
            } for h in reversed(history)]), use_container_width=True, hide_index=True)


def _render_command_error(result: dict) -> None:
    st.error(result.get("stderr") or "Command failed.")
    st.code(" ".join(result.get("command") or []))


def _render_signal_section(allocation, screener_entry: dict | None) -> None:
    st.subheader(f"Today's allocation · State: {allocation.state}")
    s1, s2, s3, s4 = st.columns(4)
    s1.metric("Regime", allocation.regime)
    s2.metric("Trend (50 vs 200)", allocation.trend)
    s3.metric("Momentum", allocation.momentum)
    s4.metric("Volatility", allocation.volatility)

    st.markdown("**Target allocation (before → after overlays)**")
    a1, a2, a3 = st.columns(3)
    a1.metric("TQQQ", f"{allocation.tqqq_target:.1%}", f"{allocation.tqqq_target - allocation.base_tqqq:+.1%} vs base")
    a2.metric("SQQQ", f"{allocation.sqqq_target:.1%}", f"{allocation.sqqq_target - allocation.base_sqqq:+.1%} vs base")
    a3.metric("Cash", f"{allocation.cash_target:.1%}")
    st.caption(f"Parameter revision: `{PositionTradingConfig().parameter_hash()}` · overlays applied in order: breadth → VIX → drawdown")
    st.dataframe(pd.DataFrame(allocation.overlays), use_container_width=True, hide_index=True)
    with st.expander("Decision reasoning", expanded=False):
        st.write("\n".join(f"- {line}" for line in allocation.reasoning))

    st.divider()
    st.subheader("Dry-run screener output (share deltas)")
    if not screener_entry:
        st.info(
            "Click **🎯 Run dry-run screener** above to fetch current `TQQQ`/`SQQQ` prices and compute exact share "
            "deltas against your paper account (or `$100,000` with zero holdings if no paper ledger exists yet)."
        )
        return
    result = screener_entry["result"]
    st.caption(f"Last run at {screener_entry['ran_at']} · read-only dry-run")
    if result["ok"]:
        payload = result["payload"]
        basis = (payload.get("inputs") or {}).get("share_deltas_basis")
        if basis:
            st.caption(f"Share delta basis: {basis}")
        st.dataframe(
            pd.DataFrame(payload.get("paper_share_deltas", [])),
            use_container_width=True,
            hide_index=True,
        )
        with st.expander("Full screener JSON"):
            st.json(payload)
    else:
        _render_command_error(result)


def _render_backtest_section(backtest_entry: dict | None) -> None:
    st.subheader("Dry-run backtest (±3× NDX proxy)")
    st.caption(
        "Uses full `^NDX` history after the 200-day SMA warm-up with synthetic `+3×`/`-3×` NDX daily returns, "
        "1-bar execution delay (next close), `0.15%` cost per traded ETF weight, VIX filter, and strategy drawdown protection."
    )
    if not backtest_entry:
        st.info("Click **📈 Run dry-run backtest** above to run the full-history proxy simulation and research diagnostics.")
        return
    result = backtest_entry["result"]
    st.caption(f"Last run at {backtest_entry['ran_at']}")
    if result["ok"]:
        payload = result["payload"]
        _render_backtest(payload.get("backtest") or {})
        _render_analytics(payload.get("analytics"))
        with st.expander("Full JSON"):
            st.json(payload)
    else:
        _render_command_error(result)


def _render_real_etf_section(real_entry: dict | None, etf_source: str) -> None:
    st.subheader("Real-ETF validation (actual TQQQ / SQQQ)")
    st.caption(
        f"Current sidebar source: **{etf_source}**. Starts where both `TQQQ` and `SQQQ` have data, runs the same "
        "v2.0 rules on real ETF returns, and compares side-by-side against the `±3×` proxy over the identical window."
    )
    if not real_entry:
        st.info("Click **🧪 Run real-ETF validation** above to validate the strategy on actual `TQQQ` / `SQQQ` price history.")
        return
    result = real_entry["result"]
    st.caption(f"Last run at {real_entry['ran_at']} · source `{real_entry.get('etf_source', etf_source)}`")
    if result["ok"]:
        payload = result["payload"]
        _render_backtest(
            payload.get("backtest") or {},
            proxy=payload.get("backtest_proxy_same_window"),
            validation=payload.get("real_data_validation"),
        )
        _render_analytics(payload.get("analytics"))
        with st.expander("Full JSON"):
            st.json(payload)
    else:
        _render_command_error(result)


def _render_paper_section(paper_status: dict | None) -> None:
    st.subheader("Paper account (local ledger)")
    st.caption(
        "Tracks a persistent local JSON ledger (`output/position_trading_paper/account.json`) starting at `$100,000` cash. "
        "Each step marks NAV at actual `TQQQ`/`SQQQ` closes, updates drawdown protection, and rebalances near the close."
    )
    if paper_status:
        if paper_status["ok"]:
            applied = paper_status["applied"]
            (st.success if applied else st.info)(
                f"Paper account stepped to the latest close (at {paper_status['ran_at']})."
                if applied else f"Already up to date for the latest close; nothing changed (checked at {paper_status['ran_at']})."
            )
        else:
            _render_command_error(paper_status["result"])
    try:
        ledger = load_account(Path(__file__).resolve().parents[1] / default_account_path())
    except Exception as exc:
        ledger = None
        st.error(f"Paper ledger could not be read: {exc}")
    _render_paper_account(ledger)


def render_position_trading_page() -> None:
    inject_css, page_audience_note, safe_set_page_config = _safe_import_ui_helpers()
    safe_set_page_config(page_title="Position Trading | StockSight", page_icon="🧭", layout="wide")
    inject_css()

    st.title("🧭 NDX Systematic Position Trading (v2.0 rules)")
    page_audience_note(
        "Daily-close systematic TQQQ / SQQQ / cash allocation.",
        "Regime → momentum → volatility sizing, then breadth, VIX and drawdown overlays. "
        "Default execution is dry-run/paper; no live order adapter is enabled.",
    )
    st.warning(
        "Research and paper-trading tool only. Leveraged ETFs can lose substantially. "
        "Any performance expectations quoted in the rule source are not verified by this tool."
    )

    cfg = PositionTradingConfig()
    st.sidebar.markdown("### Position-Trading Controls")
    execution_mode = st.sidebar.selectbox(
        "Execution mode",
        ("dry_run", "paper"),
        index=0,
        help="Both modes are non-live. Live broker execution is disabled on this screen.",
    )
    kill_switch = st.sidebar.toggle(
        "Kill switch",
        value=True,
        help="Safety lock preventing live order routing even if live mode were configured.",
    )
    st.sidebar.number_input(
        "Reference notional (USD)",
        min_value=1_000.0,
        value=100_000.0,
        step=10_000.0,
        help="Reference capital shown for context. CLI backtests and new paper accounts start at $100,000 by default.",
    )
    use_breadth = st.sidebar.checkbox(
        "Provide Nasdaq breadth manually",
        value=False,
        help="Optional % of Nasdaq stocks above their 200-day SMA. Applies only to today's signal, screener, and paper step (not historical backtests).",
    )
    breadth_pct = (
        st.sidebar.number_input("% of Nasdaq stocks above 200d SMA", min_value=0.0, max_value=100.0, value=50.0, step=1.0)
        if use_breadth else None
    )
    if not use_breadth:
        st.sidebar.caption("No breadth feed is built in: the breadth filter is skipped (shown as unavailable).")
    etf_source = st.sidebar.selectbox(
        "Real-ETF data source",
        ("yahoo", "polygon"),
        index=0,
        help="Source used by 'Run real-ETF validation' to fetch historical TQQQ and SQQQ daily bars.",
    )
    if etf_source == "polygon":
        has_key = PolygonPositionProvider().has_key
        st.sidebar.caption(
            "Polygon/Massive key found." if has_key
            else "No POLYGON_API_KEY / MASSIVE_API_KEY found: the real-ETF run will fail until one is set."
        )

    st.session_state.setdefault("pt_nav_section", _SECTION_SIGNAL)

    st.markdown("### Actions & what each button does")
    clicked: dict[str, bool] = {}
    for row_start in range(0, len(_ACTION_SPECS), 3):
        row_specs = _ACTION_SPECS[row_start : row_start + 3]
        row_cols = st.columns(3)
        for col, spec in zip(row_cols, row_specs):
            with col:
                with st.container(border=True):
                    clicked[spec["id"]] = st.button(
                        spec["label"],
                        key=f"pt_btn_{spec['id']}",
                        help=spec["help"],
                        use_container_width=True,
                    )
                    st.caption(spec["description"])

    exec_cfg = ExecutionConfig(mode=execution_mode, kill_switch=kill_switch)
    _, reason = validate_execution_config(exec_cfg)
    with st.expander("🛠️ CLI equivalents & execution status", expanded=False):
        st.caption(f"Execution: **{execution_mode}** · {reason} · Real-ETF source: **{etf_source}**")
        st.code(
            "python scripts/run_position_trading.py --once --mode dry_run\n"
            "python scripts/run_position_trading.py --once --backtest --mode dry_run\n"
            "python scripts/run_position_trading.py --once --real-etfs --mode dry_run\n"
            "python scripts/run_position_trading.py --once --paper-step --mode dry_run",
            language="bash",
        )

    provider = YahooPositionProvider(Path("output") / "position_trading_cache")
    try:
        ndx = provider.fetch("^NDX", period="max", force=clicked["refresh"])
    except Exception as exc:
        st.error(f"NDX data unavailable: {exc}")
        return

    vix_df = None
    try:
        vix_df = provider.fetch("^VIX", period="max", force=clicked["refresh"])
    except Exception as exc:
        st.warning(f"VIX unavailable ({exc}); VIX overlay skipped.")
    for warning in provider.last_warnings:
        st.warning(warning)

    ind = compute_indicators(ndx, cfg)
    last_date = ind.index[-1] if not ind.empty else None
    vix_now = latest_aligned_value(vix_df, last_date)
    allocation = evaluate_position(ndx, cfg, vix=vix_now, breadth_pct=breadth_pct)
    values = allocation.indicators

    def _fmt(key: str, pattern: str) -> str:
        value = values.get(key)
        return pattern.format(value) if value is not None else "n/a"

    date_label = str(allocation.date.date()) if allocation.date is not None else "n/a"

    if clicked["refresh"]:
        st.success(f"Refreshed `^NDX` and `^VIX` daily cache (latest close: {date_label}).")
        st.session_state["pt_nav_section"] = _SECTION_SIGNAL

    if clicked["screener"]:
        with st.spinner("Running the fixed dry-run screener command..."):
            result = run_position_command(backtest=False, breadth_pct=breadth_pct)
        st.session_state["pt_screener_result"] = {
            "result": result,
            "ran_at": datetime.now().strftime("%H:%M:%S"),
        }
        st.session_state["pt_nav_section"] = _SECTION_SIGNAL

    if clicked["backtest"]:
        with st.spinner("Running the fixed dry-run backtest command..."):
            result = run_position_command(backtest=True, breadth_pct=breadth_pct)
        st.session_state["pt_backtest_result"] = {
            "result": result,
            "ran_at": datetime.now().strftime("%H:%M:%S"),
        }
        st.session_state["pt_nav_section"] = _SECTION_BACKTEST

    if clicked["real_etf"]:
        with st.spinner(f"Running the real-ETF validation backtest ({etf_source})..."):
            result = run_position_command(real_etfs=True, etf_source=etf_source, breadth_pct=breadth_pct)
        st.session_state["pt_real_result"] = {
            "result": result,
            "etf_source": etf_source,
            "ran_at": datetime.now().strftime("%H:%M:%S"),
        }
        st.session_state["pt_nav_section"] = _SECTION_REAL_ETF

    if clicked["paper"]:
        with st.spinner("Stepping the paper account to the latest close..."):
            result = run_position_command(paper_step=True, breadth_pct=breadth_pct)
        st.session_state["pt_paper_status"] = {
            "ok": result["ok"],
            "applied": bool(result.get("payload", {}).get("paper_account", {}).get("applied")) if result["ok"] else False,
            "result": result,
            "ran_at": datetime.now().strftime("%H:%M:%S"),
        }
        st.session_state["pt_nav_section"] = _SECTION_PAPER

    st.markdown("### Latest market snapshot")
    c1, c2, c3 = st.columns(3)
    c1.metric("NDX close", _fmt("close", "{:,.2f}"))
    c2.metric("200d SMA", _fmt("sma_regime", "{:,.2f}"))
    c3.metric("50d SMA", _fmt("sma_trend", "{:,.2f}"))
    c4, c5, c6 = st.columns(3)
    c4.metric("20d ROC", _fmt("roc_pct", "{:+.2f}%"))
    c5.metric("ATR(20) / Close", "n/a" if values.get("atr_pct") is None else f"{values['atr_pct']:.2%}")
    c6.metric("VIX", _fmt("vix", "{:.1f}"))
    st.caption(
        f"Data as of **{date_label}** · State **{allocation.state}** · "
        f"Target: **TQQQ {allocation.tqqq_target:.0%} / SQQQ {allocation.sqqq_target:.0%} / Cash {allocation.cash_target:.0%}**"
    )

    st.divider()
    st.markdown("**Navigate sections** (results stay saved while you switch views)")
    active_section = st.radio(
        "Navigate sections",
        _SECTIONS,
        horizontal=True,
        key="pt_nav_section",
        label_visibility="collapsed",
    )

    if active_section == _SECTION_SIGNAL:
        _render_signal_section(allocation, st.session_state.get("pt_screener_result"))
    elif active_section == _SECTION_BACKTEST:
        _render_backtest_section(st.session_state.get("pt_backtest_result"))
    elif active_section == _SECTION_REAL_ETF:
        _render_real_etf_section(st.session_state.get("pt_real_result"), etf_source)
    else:
        _render_paper_section(st.session_state.get("pt_paper_status"))
