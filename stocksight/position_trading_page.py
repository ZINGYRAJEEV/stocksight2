"""Streamlit UI for the systematic NDX / TQQQ / SQQQ position-trading system (v2.0 rules)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pandas as pd
import streamlit as st

from position_trading_execution import ExecutionConfig, validate_execution_config
from position_trading_paper import account_summary, default_account_path, load_account
from position_trading_provider import PolygonPositionProvider, YahooPositionProvider
from position_trading_screener import run_position_command, run_position_in_app
from position_trading_strategy import (
    PositionTradingConfig,
    compute_indicators,
    evaluate_position,
    latest_aligned_value,
)


@st.cache_data(ttl=86_400, show_spinner=False)
def _fetch_breadth_yahoo() -> tuple:
    """Fetch NDX-100 breadth from Yahoo Finance, cached for 24 h."""
    from breadth_etoro import compute_ndx_breadth_yahoo
    return compute_ndx_breadth_yahoo()


_SECTION_SIGNAL = "🎯 Signal & Dry-Run Screener"
_SECTION_BACKTEST = "📈 Dry-Run Backtest (±3x Proxy)"
_SECTION_REAL_ETF = "🧪 Real-ETF Validation"
_SECTION_PAPER = "📝 Paper Account"
_SECTIONS = (_SECTION_SIGNAL, _SECTION_BACKTEST, _SECTION_REAL_ETF, _SECTION_PAPER)

_RUNNER_IN_APP = "⚡ In-app (run directly on screen)"
_RUNNER_CLI = "💻 CLI subprocess (scripts/run_position_trading.py)"
_RUNNERS = (_RUNNER_IN_APP, _RUNNER_CLI)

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


_WORKFLOW_STEPS = (
    {
        "id": "refresh",
        "num": 1,
        "label": "🔄 Refresh data",
        "when": "After the 4:00 pm ET close",
        "tip": "Pull today's ^NDX and ^VIX closes so the signal uses the final bar.",
    },
    {
        "id": "review",
        "num": 2,
        "label": "👀 Review signal",
        "when": "Check state & overlays",
        "tip": "Opens the Signal section: read State, target TQQQ/SQQQ/Cash and the overlay table.",
    },
    {
        "id": "screener",
        "num": 3,
        "label": "🎯 Get share deltas",
        "when": "Before the next close",
        "tip": "Runs the dry-run screener: live TQQQ/SQQQ prices → exact shares to buy/sell.",
    },
    {
        "id": "orders",
        "num": 4,
        "label": "🧾 Orders placed",
        "when": "At your broker (manual)",
        "tip": "Place the share deltas yourself near the close, then confirm here. This screen never sends orders.",
    },
    {
        "id": "paper",
        "num": 5,
        "label": "📝 Record paper",
        "when": "Log the day",
        "tip": "Steps the local paper ledger to the latest close so NAV and drawdown protection stay current.",
    },
)
_WORKFLOW_DAILY_IDS = tuple(step["id"] for step in _WORKFLOW_STEPS)


def _wf_state() -> dict:
    """Today's workflow checklist (resets automatically on a new calendar day)."""
    today = datetime.now().date().isoformat()
    state = st.session_state.get("pt_workflow")
    if not state or state.get("date") != today:
        state = {"date": today, "done": []}
        st.session_state["pt_workflow"] = state
    return state


def _wf_mark(step_id: str) -> None:
    state = _wf_state()
    if step_id not in state["done"]:
        state["done"].append(step_id)


def _screener_trade_moves(entry: dict | None) -> list[str] | None:
    """None = screener not run yet; [] = no trade needed; otherwise e.g. ['TQQQ +12', 'SQQQ -40']."""
    if not entry or not entry.get("result", {}).get("ok"):
        return None
    moves = []
    for row in entry["result"].get("payload", {}).get("paper_share_deltas") or []:
        try:
            delta = int(row.get("delta") or 0)
        except (TypeError, ValueError):
            continue
        if delta:
            moves.append(f"{row.get('symbol')} {delta:+,d}")
    return moves


def _workflow_dot(done: set[str], next_id: str | None, trade_moves: list[str] | None) -> str:
    """Graphviz DOT for the daily workflow; finished steps are green, the next step is amber."""

    def node(node_id: str, label: str, status_id: str | None = None, shape: str = "box") -> str:
        status_id = status_id or node_id
        if status_id in done:
            fill, border, pen, label = "#d1fae5", "#059669", "1.5", f"✓ {label}"
        elif status_id == next_id:
            fill, border, pen, label = "#fef3c7", "#d97706", "3", f"▶ {label}"
        else:
            fill, border, pen = "#f3f4f6", "#9ca3af", "1.2"
        style = "filled" if shape == "diamond" else "rounded,filled"
        return (
            f'{node_id} [label="{label}", shape={shape}, style="{style}", fillcolor="{fill}", '
            f'color="{border}", penwidth={pen}, fontcolor="#111827"];'
        )

    if trade_moves is None:
        decision = "Any share\\ndelta ≠ 0?"
    elif trade_moves:
        decision = "Any share\\ndelta ≠ 0?\\n→ YES"
    else:
        decision = "Any share\\ndelta ≠ 0?\\n→ NO"
    orders_label = "4. Place orders at broker\\n" + (", ".join(trade_moves) if trade_moves else "(near the close)")
    # Step 4 completes through whichever branch applies today.
    orders_status = "orders" if trade_moves != [] else "__orders_branch"
    hold_status = "orders" if trade_moves == [] else "__hold_branch"
    yes_style = 'color="#d97706", penwidth=2' if trade_moves else 'color="#6b7280"'
    no_style = 'color="#d97706", penwidth=2' if trade_moves == [] else 'color="#6b7280"'

    lines = [
        "digraph workflow {",
        'rankdir=LR; bgcolor="transparent"; nodesep=0.35; ranksep=0.45;',
        'node [fontname="Helvetica", fontsize=11, margin="0.15,0.08"];',
        'edge [color="#6b7280", fontcolor="#6b7280", fontname="Helvetica", fontsize=10];',
        'start [label="Market closed\\n(≥ 4:00 pm ET)", shape=oval, style=filled, fillcolor="#e0e7ff", '
        'color="#6366f1", fontcolor="#111827"];',
        node("refresh", "1. Refresh data\\n(^NDX, ^VIX)"),
        node("review", "2. Review signal\\nstate · targets · overlays"),
        node("screener", "3. Run screener\\n→ share deltas"),
        node("decision", decision, status_id="screener", shape="diamond"),
        node("orders", orders_label, status_id=orders_status),
        node("hold", "4. Hold — no trade\\n(confirm)", status_id=hold_status),
        node("paper", "5. Step paper ledger\\n(record the day)"),
        'done [label="Done for today", shape=oval, style=filled, fillcolor="#e0e7ff", color="#6366f1", fontcolor="#111827"];',
        'weekly [label="Weekly (e.g. Friday):\\nbacktest + real-ETF\\nvalidation", shape=note, style=filled, '
        'fillcolor="#f5f3ff", color="#8b5cf6", fontcolor="#111827"];',
        "start -> refresh -> review -> screener -> decision;",
        f'decision -> orders [label="yes", {yes_style}];',
        f'decision -> hold [label="no", {no_style}];',
        "orders -> paper; hold -> paper; paper -> done;",
        'done -> weekly [style=dashed, color="#8b5cf6"];',
        "}",
    ]
    return "\n".join(lines)


def _render_workflow_guide(screener_entry: dict | None) -> dict[str, bool]:
    """Flowchart + step buttons for the daily routine. Returns which workflow buttons were clicked."""
    state = _wf_state()
    done = set(state["done"])
    trade_moves = _screener_trade_moves(screener_entry)
    next_id = next((sid for sid in _WORKFLOW_DAILY_IDS if sid not in done), None)
    wf_clicked: dict[str, bool] = {}

    with st.expander("🗺️ How to trade using this screen (daily workflow)", expanded=True):
        progress = sum(sid in done for sid in _WORKFLOW_DAILY_IDS)
        st.progress(
            progress / len(_WORKFLOW_DAILY_IDS),
            text=(
                f"Today's checklist: {progress}/{len(_WORKFLOW_DAILY_IDS)} done"
                + ("  ·  ✅ All done for today" if next_id is None else "")
            ),
        )
        st.graphviz_chart(_workflow_dot(done, next_id, trade_moves), use_container_width=True)
        st.caption("Click the steps in order (1 → 5). The highlighted button is your next step; finished steps turn green above.")

        cols = st.columns(len(_WORKFLOW_STEPS))
        for col, step in zip(cols, _WORKFLOW_STEPS):
            sid = step["id"]
            label = f"{step['num']} · {step['label']}"
            help_text = step["tip"]
            disabled = False
            if sid == "orders":
                if trade_moves is None:
                    disabled = "screener" not in done
                    help_text += " Run step 3 first to see what to trade."
                elif trade_moves:
                    label = "4 · 🧾 Mark orders placed"
                    help_text = f"Trade today: {', '.join(trade_moves)}. Place these at your broker, then click to confirm."
                else:
                    label = "4 · ✋ Confirm no trade"
                    help_text = "All share deltas are 0: hold positions today. Click to confirm."
            with col:
                with st.container(border=True):
                    wf_clicked[sid] = st.button(
                        label,
                        key=f"pt_wf_{sid}",
                        help=help_text,
                        type="primary" if sid == next_id else "secondary",
                        disabled=disabled,
                        use_container_width=True,
                    )
                    status = "✅ Done" if sid in done else ("➡️ Next" if sid == next_id else "⏳ Pending")
                    st.caption(f"**{status}** · {step['when']}")

        w1, w2, w3 = st.columns([2, 2, 1])
        with w1:
            wf_clicked["backtest"] = st.button(
                "📈 Weekly · Run backtest" + (" ✓" if "backtest" in done else ""),
                key="pt_wf_backtest",
                help="Sanity-check the rules on full NDX history (±3× proxy). Once a week is enough.",
                use_container_width=True,
            )
        with w2:
            wf_clicked["real_etf"] = st.button(
                "🧪 Weekly · Validate on real ETFs" + (" ✓" if "real_etf" in done else ""),
                key="pt_wf_real_etf",
                help="Compare the proxy against actual TQQQ/SQQQ history to confirm tracking is still sane.",
                use_container_width=True,
            )
        with w3:
            if st.button("↺ Reset today", key="pt_wf_reset", help="Clear today's checklist and start over.", use_container_width=True):
                state["done"] = []

    if wf_clicked.get("review"):
        _wf_mark("review")
        st.session_state["pt_nav_section"] = _SECTION_SIGNAL
    if wf_clicked.get("orders"):
        _wf_mark("orders")
    return wf_clicked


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


def _runner_badge(entry: dict) -> str:
    runner = entry.get("runner") or entry.get("result", {}).get("runner", "cli")
    return "⚡ in-app" if runner == "in_app" else "💻 CLI"


def _run_position_action(
    *,
    action: str,
    runner_mode: str,
    etf_source: str,
    breadth_pct: float | None,
    account_value: float,
    execution_mode: str,
    kill_switch: bool,
    ndx,
    vix_df,
    provider: YahooPositionProvider,
    switch_section: bool = True,
) -> None:
    """Execute one position-trading action via the chosen runner and persist to session_state."""
    is_in_app = runner_mode == _RUNNER_IN_APP
    flags = {
        "screener": dict(backtest=False, real_etfs=False, paper_step=False),
        "backtest": dict(backtest=True, real_etfs=False, paper_step=False),
        "real_etf": dict(backtest=False, real_etfs=True, paper_step=False),
        "paper": dict(backtest=False, real_etfs=False, paper_step=True),
    }[action]
    spinner_text = {
        "screener": "Running dry-run screener...",
        "backtest": "Running dry-run backtest...",
        "real_etf": f"Running real-ETF validation ({etf_source})...",
        "paper": "Stepping the paper account to the latest close...",
    }[action]

    with st.spinner(spinner_text):
        if is_in_app:
            result = run_position_in_app(
                **flags,
                etf_source=etf_source,
                breadth_pct=breadth_pct,
                account_value=account_value,
                mode=execution_mode,
                kill_switch_on=kill_switch,
                ndx=ndx,
                vix_df=vix_df,
                provider=provider,
                paper_cash=account_value,
            )
        else:
            result = run_position_command(
                **flags,
                etf_source=etf_source,
                breadth_pct=breadth_pct,
            )

    ran_at = datetime.now().strftime("%H:%M:%S")
    runner_tag = result.get("runner", "in_app" if is_in_app else "cli")
    target_section = {
        "screener": _SECTION_SIGNAL,
        "backtest": _SECTION_BACKTEST,
        "real_etf": _SECTION_REAL_ETF,
        "paper": _SECTION_PAPER,
    }[action]
    if action == "screener":
        st.session_state["pt_screener_result"] = {"result": result, "ran_at": ran_at, "runner": runner_tag}
    elif action == "backtest":
        st.session_state["pt_backtest_result"] = {"result": result, "ran_at": ran_at, "runner": runner_tag}
    elif action == "real_etf":
        st.session_state["pt_real_result"] = {
            "result": result,
            "etf_source": etf_source,
            "ran_at": ran_at,
            "runner": runner_tag,
        }
    elif action == "paper":
        st.session_state["pt_paper_status"] = {
            "ok": result["ok"],
            "applied": bool(result.get("payload", {}).get("paper_account", {}).get("applied")) if result["ok"] else False,
            "result": result,
            "ran_at": ran_at,
            "runner": runner_tag,
        }
    if result.get("ok"):
        _wf_mark(action)
    if switch_section:
        st.session_state["pt_nav_section"] = target_section


def _render_signal_section(allocation, screener_entry: dict | None, run_inline) -> None:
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
    head_col, btn_col = st.columns([3, 1])
    with head_col:
        st.subheader("Dry-run screener output (share deltas)")
    with btn_col:
        if st.button("🎯 Run screener here", key="pt_inline_screener", use_container_width=True):
            run_inline("screener")
            st.rerun()
    if not screener_entry:
        st.info(
            "Click **🎯 Run dry-run screener** above (or **🎯 Run screener here**) to fetch current `TQQQ`/`SQQQ` "
            "prices and compute exact share deltas against your paper account or reference notional."
        )
        return
    result = screener_entry["result"]
    st.caption(f"Last run at {screener_entry['ran_at']} · {_runner_badge(screener_entry)} · read-only dry-run")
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


def _render_backtest_section(backtest_entry: dict | None, run_inline) -> None:
    head_col, btn_col = st.columns([3, 1])
    with head_col:
        st.subheader("Dry-run backtest (±3× NDX proxy)")
    with btn_col:
        if st.button("📈 Run backtest here", key="pt_inline_backtest", use_container_width=True):
            run_inline("backtest")
            st.rerun()
    st.caption(
        "Uses full `^NDX` history after the 200-day SMA warm-up with synthetic `+3×`/`-3×` NDX daily returns, "
        "1-bar execution delay (next close), `0.15%` cost per traded ETF weight, VIX filter, and strategy drawdown protection."
    )
    if not backtest_entry:
        st.info("Click **📈 Run dry-run backtest** above (or **📈 Run backtest here**) to run the full-history simulation.")
        return
    result = backtest_entry["result"]
    st.caption(f"Last run at {backtest_entry['ran_at']} · {_runner_badge(backtest_entry)}")
    if result["ok"]:
        payload = result["payload"]
        _render_backtest(payload.get("backtest") or {})
        _render_analytics(payload.get("analytics"))
        with st.expander("Full JSON"):
            st.json(payload)
    else:
        _render_command_error(result)


def _render_real_etf_section(real_entry: dict | None, etf_source: str, run_inline) -> None:
    head_col, btn_col = st.columns([3, 1])
    with head_col:
        st.subheader("Real-ETF validation (actual TQQQ / SQQQ)")
    with btn_col:
        if st.button("🧪 Run validation here", key="pt_inline_real_etf", use_container_width=True):
            run_inline("real_etf")
            st.rerun()
    st.caption(
        f"Current sidebar source: **{etf_source}**. Starts where both `TQQQ` and `SQQQ` have data, runs the same "
        "v2.0 rules on real ETF returns, and compares side-by-side against the `±3×` proxy over the identical window."
    )
    if not real_entry:
        st.info("Click **🧪 Run real-ETF validation** above (or **🧪 Run validation here**) to validate on actual `TQQQ`/`SQQQ` history.")
        return
    result = real_entry["result"]
    st.caption(
        f"Last run at {real_entry['ran_at']} · {_runner_badge(real_entry)} · "
        f"source `{real_entry.get('etf_source', etf_source)}`"
    )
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


def _render_paper_section(paper_status: dict | None, run_inline) -> None:
    head_col, btn_col = st.columns([3, 1])
    with head_col:
        st.subheader("Paper account (local ledger)")
    with btn_col:
        if st.button("📝 Step paper here", key="pt_inline_paper", use_container_width=True):
            run_inline("paper")
            st.rerun()
    st.caption(
        "Tracks a persistent local JSON ledger (`output/position_trading_paper/account.json`) starting at `$100,000` cash. "
        "Each step marks NAV at actual `TQQQ`/`SQQQ` closes, updates drawdown protection, and rebalances near the close."
    )
    if paper_status:
        if paper_status["ok"]:
            applied = paper_status["applied"]
            badge = _runner_badge(paper_status)
            (st.success if applied else st.info)(
                f"Paper account stepped to the latest close ({badge} at {paper_status['ran_at']})."
                if applied else f"Already up to date for the latest close; nothing changed ({badge} at {paper_status['ran_at']})."
            )
        else:
            _render_command_error(paper_status["result"])
    try:
        ledger = load_account(Path(__file__).resolve().parents[1] / default_account_path())
    except Exception as exc:
        ledger = None
        st.error(f"Paper ledger could not be read: {exc}")
    _render_paper_account(ledger)


def _render_strategy_explainer() -> None:
    """Collapsible plain-language tiles explaining how the strategy works."""
    import streamlit as st

    st.markdown("#### 📖 How does this strategy work? *(click any tile to read)*")

    with st.expander("🏫 What is NDX and why TQQQ / SQQQ?", expanded=False):
        st.markdown("""
**NASDAQ-100 (NDX)** is like a school's top 100 students — Apple, Microsoft, Google, Amazon and their friends.
When they do well, NDX goes up. When they struggle, NDX goes down.

The strategy drives **one of three cars** depending on the weather:

| Car | What it does | When |
|---|---|---|
| 🏎️ **TQQQ** | Turbo car — moves **3× faster** when market rises | Sunny weather |
| 🛡️ **SQQQ** | Reverse car — earns money when market **falls** | Storm |
| 💵 **Cash** | Park the car safely | Foggy / uncertain |

> **Why turbo (3×)?** A normal NDX fund gains ~1% when the index rises 1%.
> TQQQ gains ~3%. That means bigger wins in bull markets — but also bigger losses in
> bear markets, which is exactly why the robot switches cars before storms arrive.
        """)

    with st.expander("🚦 The Traffic Light — 5 things checked every day", expanded=False):
        st.markdown("""
Every evening after market close, the robot checks **5 things** about NDX:

**1. 🗓️ The 200-day mood line** *(long-term health)*
> Has the market been mostly happy for the past year?
> If the current price is **above** this line → the market is fundamentally healthy.

**2. 📈 The 50-day mood line** *(recent momentum)*
> Is the recent mood better than the long-term mood?
> If the 50-day line is **above** the 200-day line → things are getting better, not worse.

**3. ⚡ ROC — Rate of Change** *(is it speeding up?)*
> How fast is the market moving over the last 20 days?
> Positive ROC = market is climbing. Negative ROC = market is sliding.

**4. 😨 VIX — The Fear Meter** *(how scared is everyone?)*
> VIX is Wall Street's official "panic-o-meter."
> Low VIX (< 20) = calm. High VIX (> 30) = investors are running around screaming.

**5. 🛣️ ATR — Road Bumpiness** *(volatility)*
> ATR measures how much NDX moves up and down each day.
> High ATR = very bumpy road → drive slower even if the direction is right.
        """)

    with st.expander("🌈 The Four Market States", expanded=False):
        st.markdown("""
Based on those 5 checks, the robot puts the market into **one of four states**:

| State | Conditions | Action | Why |
|---|---|---|---|
| ☀️ **Bull Strong** | Price > 200d, 50d > 200d, ROC > 0, low volatility | 100% TQQQ | Full turbo — everything green |
| 🌤️ **Bull Weak** | Price > 200d but ROC < 0 OR high volatility | 50% TQQQ | Sunny but conditions not ideal — half speed |
| 🌧️ **Bear Trend** | Price < 200d, ROC < 0, 50d < 200d | Small SQQQ | Storm confirmed — earn from the fall |
| ⛅ **Bear Cash** | Price < 200d but signals mixed | 100% Cash | Uncertain storm — park and wait |

> The key rule: **never fight the primary trend.**
> If the 200-day line is broken, the turbo car is parked — full stop.
        """)

    with st.expander("🛡️ The Four Safety Guards (Overlays)", expanded=False):
        st.markdown("""
Even when the traffic light says **Go**, four safety guards can slow things down.
They multiply the TQQQ allocation — a guard at 0.8× reduces a 100% position to 80%.

**Guard 1 — Breadth 🌐**
> *"Are MOST stocks going up, or just a few big ones carrying everything?"*
>
> If only 20% of stocks are above their 50-day average, the rally is fragile.
> The breadth guard trims TQQQ when fewer than half the market is participating.

**Guard 2 — VIX Spike 😱**
> *"Did fear suddenly jump today, even if it was calm yesterday?"*
>
> A sudden VIX surge (even during a bull state) is a warning shot.
> This guard trims TQQQ when fear spikes above the threshold.

**Guard 3 — Drawdown 📉**
> *"Have we already lost too much from the recent peak?"*
>
> If TQQQ has already fallen 15% from its recent high, something is wrong.
> The drawdown guard reduces exposure to limit further damage.

**Guard 4 — ROC Acceleration ⚠️ (OFF)**
> *"Is momentum slowing down — the market decelerating like a car lifting off the gas?"*
>
> This guard was tested but **failed validation** — it reduced returns in every sub-period
> tested across 40 years of NDX history. It is switched off by default and should not be enabled.
        """)

    with st.expander("📅 A Day in the Life of the Robot", expanded=False):
        st.markdown("""
```
4:00 PM ET — Market closes 🔔

Robot wakes up 🤖

Step 1: Fetch NDX closing price from Yahoo Finance
Step 2: Compute indicators
        → 200-day SMA: 18,200   Current price: 19,500 ✅ above
        → 50-day SMA:  18,900                           ✅ above 200d
        → 20-day ROC:  +6.2%                            ✅ positive
        → VIX:         16.4                             ✅ calm
        → ATR:         1.8%                             ✅ normal

Step 3: Classify state
        → ☀️ BULL STRONG

Step 4: Base allocation = 100% TQQQ

Step 5: Run safety guards
        → Breadth:   68% stocks above 50d MA  ✅ no trim
        → VIX:       16.4, calm               ✅ no trim
        → Drawdown:  -2% from peak            ✅ no trim
        → ROC-accel: OFF

Step 6: Final allocation = 100% TQQQ
Step 7: Log to paper ledger (no real money moved)
```

Next morning the holdings reflect last night's decision. If tomorrow's close changes
any of the 5 inputs enough to flip the state, the robot rebalances again.
        """)

    with st.expander("💡 Why not just buy and hold NDX?", expanded=False):
        st.markdown("""
You could — and in a straight bull market, buy-and-hold NDX does well.
Here is what the robot adds:

| Situation | Buy & Hold NDX | This Robot |
|---|---|---|
| 2017–2021 bull run | ✅ Great gains | ✅ Turbo gains (TQQQ) |
| 2022 bear market | 😱 −33% drawdown | 😌 Switched to cash/SQQQ early |
| 2020 COVID crash | 😱 −28% in 5 weeks | 😌 Exited into cash before worst |
| Long sideways market | 😐 Flat | 😐 Cash / small position |

**The robot's superpower:** it doesn't hold the turbo car through a storm.
It parks before the worst damage, then gets back in when the weather clears.

**The honest downside:** sometimes it exits too early and misses a fast recovery.
That is the cost of avoiding the big crashes. Over 40 years of backtested NDX history,
the risk-adjusted return (Sharpe ratio) is meaningfully better than buy-and-hold.

> ⚠️ Backtests always look better than live trading. Past performance is not a guarantee.
> This is a research tool, not financial advice.
        """)

    with st.expander("🔑 Glossary — words you'll see on this screen", expanded=False):
        st.markdown("""
| Term | Plain English |
|---|---|
| **NDX** | NASDAQ-100 — the 100 biggest tech & growth companies |
| **TQQQ** | A fund that moves 3× as much as NDX (up or down) each day |
| **SQQQ** | A fund that moves 3× in the **opposite** direction to NDX |
| **SMA_200** | Average closing price over the last 200 trading days |
| **SMA_50** | Average closing price over the last 50 trading days |
| **ROC** | Rate of Change — how much NDX moved over 20 days (%) |
| **VIX** | CBOE Volatility Index — Wall Street's fear gauge |
| **ATR** | Average True Range — how much NDX moves per day on average |
| **Overlay** | A safety guard that can reduce (but never increase) the base allocation |
| **Sharpe ratio** | Return per unit of risk — higher is better |
| **Drawdown** | How far a price has fallen from its recent peak |
| **Bull state** | Market is healthy and trending up |
| **Bear state** | Market is broken and trending down |
| **Paper trade** | Simulated trade with no real money |
| **Dry run** | Compute the decision but don't even simulate a trade |
        """)


def render_position_trading_page() -> None:
    inject_css, page_audience_note, safe_set_page_config = _safe_import_ui_helpers()
    safe_set_page_config(page_title="Position Trading | StockSight", page_icon="🧭", layout="wide")
    inject_css()
    st.markdown(
        """
        <style>
        section.main [data-testid="stMetricValue"] > div {
            white-space: normal !important;
            overflow: visible !important;
            text-overflow: clip !important;
            font-size: clamp(1.25rem, 1.9vw, 1.95rem) !important;
            line-height: 1.2 !important;
        }
        section.main .stButton > button {
            padding: 10px 12px !important;
            letter-spacing: 0.4px !important;
            white-space: normal !important;
            line-height: 1.25 !important;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )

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

    _render_strategy_explainer()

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
    account_value = float(
        st.sidebar.number_input(
            "Reference notional (USD)",
            min_value=1_000.0,
            value=100_000.0,
            step=10_000.0,
            help="Used in In-app mode for backtest initial capital and initial paper/screener reference. CLI subprocess defaults to $100,000.",
        )
    )
    _use_breadth = st.sidebar.checkbox(
        "NDX breadth overlay",
        value=True,
        help=(
            "Auto-fetches % of NDX-100 stocks above their 50d SMA from Yahoo Finance "
            "(one batch download, cached for 24 h). Trims TQQQ when breadth < 50%."
        ),
    )
    breadth_pct: float | None = None  # resolved in main flow below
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
    st.session_state.setdefault("pt_runner_mode", _RUNNER_IN_APP)

    workflow_before = tuple(_wf_state()["done"])
    wf_clicked = _render_workflow_guide(st.session_state.get("pt_screener_result"))

    st.markdown("### Actions & what each button does")
    runner_mode = st.radio(
        "Execution engine",
        _RUNNERS,
        horizontal=True,
        key="pt_runner_mode",
        help="Choose whether buttons run directly inside this screen (fast, uses loaded data & sidebar notional) or via the CLI script.",
    )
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
    for action_id in ("refresh", "screener", "backtest", "real_etf", "paper"):
        clicked[action_id] = clicked[action_id] or bool(wf_clicked.get(action_id))

    exec_cfg = ExecutionConfig(mode=execution_mode, kill_switch=kill_switch)
    _, reason = validate_execution_config(exec_cfg)
    breadth_flag = f" --breadth-pct {breadth_pct:g}" if breadth_pct is not None else ""
    etf_flag = f" --etf-source {etf_source}" if etf_source != "yahoo" else ""
    notional_flag = f" --account {account_value:g}" if account_value != 100_000.0 else ""
    with st.expander("🛠️ CLI version commands & execution status", expanded=False):
        st.caption(
            f"Active runner: **{runner_mode}** · Execution: **{execution_mode}** ({reason}) · "
            f"Real-ETF source: **{etf_source}**"
        )
        st.code(
            f"python scripts/run_position_trading.py --once --mode dry_run{notional_flag}{breadth_flag}\n"
            f"python scripts/run_position_trading.py --once --backtest --mode dry_run{notional_flag}{breadth_flag}\n"
            f"python scripts/run_position_trading.py --once --real-etfs --mode dry_run{etf_flag}{notional_flag}{breadth_flag}\n"
            f"python scripts/run_position_trading.py --once --paper-step --mode dry_run{breadth_flag}",
            language="bash",
        )

    repo_root = Path(__file__).resolve().parents[1]
    provider = YahooPositionProvider(repo_root / "output" / "position_trading_cache")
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

    # Auto-fetch breadth (cached 24 h via @st.cache_data)
    _breadth_details: dict = {}
    if _use_breadth:
        try:
            with st.spinner("Fetching NDX-100 breadth from Yahoo Finance…"):
                _bpct, _breadth_details = _fetch_breadth_yahoo()
            breadth_pct = _bpct
        except Exception as _be:
            st.warning(f"Breadth fetch failed ({_be}); breadth overlay skipped.")

    allocation = evaluate_position(ndx, cfg, vix=vix_now, breadth_pct=breadth_pct)
    values = allocation.indicators

    def _fmt(key: str, pattern: str) -> str:
        value = values.get(key)
        return pattern.format(value) if value is not None else "n/a"

    date_label = str(allocation.date.date()) if allocation.date is not None else "n/a"

    def _trigger(action: str, switch_section: bool = True) -> None:
        _run_position_action(
            action=action,
            runner_mode=runner_mode,
            etf_source=etf_source,
            breadth_pct=breadth_pct,
            account_value=account_value,
            execution_mode=execution_mode,
            kill_switch=kill_switch,
            ndx=ndx,
            vix_df=vix_df,
            provider=provider,
            switch_section=switch_section,
        )

    def _trigger_inline(action: str) -> None:
        _trigger(action, switch_section=False)

    if clicked["refresh"]:
        st.success(f"Refreshed `^NDX` and `^VIX` daily cache (latest close: {date_label}).")
        st.session_state["pt_nav_section"] = _SECTION_SIGNAL
        st.session_state["pt_last_refresh"] = datetime.now().strftime("%H:%M:%S")
        _wf_mark("refresh")

    for action_id in ("screener", "backtest", "real_etf", "paper"):
        if clicked[action_id]:
            _trigger(action_id)

    st.markdown("### Latest market snapshot")
    c1, c2, c3 = st.columns(3)
    c1.metric("NDX close", _fmt("close", "{:,.2f}"))
    c2.metric("200d SMA", _fmt("sma_regime", "{:,.2f}"))
    c3.metric("50d SMA", _fmt("sma_trend", "{:,.2f}"))
    c4, c5, c6 = st.columns(3)
    c4.metric("20d ROC", _fmt("roc_pct", "{:+.2f}%"))
    c5.metric("ATR(20) / Close", "n/a" if values.get("atr_pct") is None else f"{values['atr_pct']:.2%}")
    c6.metric("VIX", _fmt("vix", "{:.1f}"))
    _breadth_label = (
        f"{breadth_pct:.1f}%" if breadth_pct is not None
        else ("off" if not _use_breadth else "unavailable")
    )
    _breadth_help = (
        f"{_breadth_details.get('above', '?')} above · "
        f"{_breadth_details.get('below', '?')} below · "
        f"{_breadth_details.get('failed', '?')} failed / "
        f"{_breadth_details.get('total', '?')} NDX-100 tickers · "
        "source: Yahoo Finance (cached 24 h)"
    ) if breadth_pct is not None else "NDX breadth overlay — toggle in sidebar"
    c7, c8, c9 = st.columns(3)
    c7.metric("NDX breadth", _breadth_label, help=_breadth_help)
    c8.metric("Breadth filter", "🟢 active" if breadth_pct is not None else "⚪ skipped")
    c9.metric("Overlay guard", "trim TQQQ" if (breadth_pct is not None and breadth_pct < 50) else "no trim")
    st.caption(
        f"Data as of **{date_label}** · "
        + (f"Force-refreshed at {st.session_state['pt_last_refresh']} · " if st.session_state.get("pt_last_refresh") else "")
        + f"State **{allocation.state}** · "
        f"Target: **TQQQ {allocation.tqqq_target:.0%} / SQQQ {allocation.sqqq_target:.0%} / Cash {allocation.cash_target:.0%}**"
    )

    # ── Sell / reduce alert panel ─────────────────────────────────────────────
    _alerts: list[tuple[str, str]] = []   # (severity, message)  severity: "🔴" | "🟠" | "🟡"

    _state = allocation.state
    _tqqq = allocation.tqqq_target
    _sqqq = allocation.sqqq_target

    # Primary exit: TQQQ should be zero
    if _state in ("EXTREME_BEAR", "STRONG_BEAR"):
        _alerts.append(("🔴", f"**SELL ALL TQQQ** — state is `{_state}`. NDX is below its 200d SMA with negative momentum. Target: SQQQ {_sqqq:.0%}."))
    elif _state == "BEAR_RECOVERY":
        _alerts.append(("🔴",
            "**SELL ALL TQQQ, hold cash — do NOT buy SQQQ yet.** "
            "State: `BEAR_RECOVERY`. NDX is below its 200d SMA (macro is bearish) "
            "but the 20d ROC is **positive** — the market is currently rallying. "
            "SQQQ profits only when price falls; buying it into an upward move loses money immediately. "
            "Bear-market bounces are often the sharpest moves of the cycle. "
            "**Wait for confirmation:** if ROC turns negative → SQQQ (`STRONG_BEAR`). "
            "If price crosses back above 200d SMA → TQQQ. Cash costs nothing while you wait."
        ))
    elif _state == "BEAR_CASH":
        _alerts.append(("🔴",
            "**SELL ALL TQQQ, hold cash.** "
            "State: `BEAR_CASH`. NDX is below its 200d SMA but there is no confirmed downtrend yet "
            "(ROC is not clearly negative and 50d SMA has not crossed below 200d SMA). "
            "Not safe to buy TQQQ; not confirmed enough to short with SQQQ. Hold cash and wait."
        ))

    # Partial reduce
    elif _state == "WEAK_BULL":
        _alerts.append(("🟠", f"**REDUCE TQQQ to 50%** — state is `WEAK_BULL`. NDX is above 200d SMA but 20d ROC is negative. Trim position."))
    elif _state == "MODERATE_BULL":
        _alerts.append(("🟡", f"**HOLD TQQQ at 75%** — state is `MODERATE_BULL`. Not all bull conditions met (ATR or trend not strong enough for full allocation)."))

    # Overlay trims on top of state
    for _ov in allocation.overlays:
        if _ov.get("status") == "applied":
            _name = _ov["name"]
            _detail = _ov.get("detail", "")
            if _name == "breadth":
                _alerts.append(("🟠", f"**BREADTH GUARD fired** — {_detail}. TQQQ allocation halved by breadth overlay."))
            elif _name == "vix":
                _alerts.append(("🟠", f"**VIX GUARD fired** — {_detail}. TQQQ allocation halved by VIX overlay."))
            elif _name == "drawdown":
                _alerts.append(("🟠", f"**DRAWDOWN GUARD fired** — {_detail}."))

    # All-clear
    if not _alerts and _state == "STRONG_BULL":
        _alerts.append(("🟢", "**No sell signal** — `STRONG_BULL`: NDX above 200d SMA, 50d > 200d, positive ROC, low volatility. Hold TQQQ 100%."))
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
        _render_signal_section(allocation, st.session_state.get("pt_screener_result"), _trigger_inline)
    elif active_section == _SECTION_BACKTEST:
        _render_backtest_section(st.session_state.get("pt_backtest_result"), _trigger_inline)
    elif active_section == _SECTION_REAL_ETF:
        _render_real_etf_section(st.session_state.get("pt_real_result"), etf_source, _trigger_inline)
    else:
        _render_paper_section(st.session_state.get("pt_paper_status"), _trigger_inline)

    # The flowchart is drawn before actions run; redraw once so it reflects steps completed in this run.
    if tuple(_wf_state()["done"]) != workflow_before:
        st.rerun()
