"""eToro Trading page: quote, preview and place market orders, view and close positions."""

from __future__ import annotations

import pandas as pd
import streamlit as st

try:
    from . import risk_gate
    from .etoro_client import EtoroClient, EtoroError, describe_status
except ImportError:
    import risk_gate
    from etoro_client import EtoroClient, EtoroError, describe_status


def _client() -> EtoroClient:
    if "etoro_client" not in st.session_state:
        st.session_state["etoro_client"] = EtoroClient()
    return st.session_state["etoro_client"]


def _status_bar(client: EtoroClient) -> None:
    s = client.settings
    killed, why = risk_gate.kill_switch_status()
    count, used = risk_gate.today_buy_usage()
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Account", "REAL 💰" if s.is_real else "DEMO 🧪")
    c2.metric("Max order exposure", f"${s.max_order_usd:,.0f}")
    c3.metric("Risk-gate buys today", f"{count}", f"₹{used:,.0f} used", delta_color="off")
    c4.metric("Kill switch", "ON ⛔" if killed else "off")
    if killed:
        st.error(f"Kill switch is on: {why}. New positions are blocked; closing is still allowed.")
    if s.is_real:
        st.warning("ETORO_ENV=real — orders on this page use REAL money.")


def _setup_help() -> None:
    st.info("eToro keys are not configured.")
    st.markdown(
        "1. In eToro: **Settings → Trading → API Key Management**, create a key for the **Virtual (demo)** "
        "environment first.\n"
        "2. Add to `.streamlit/secrets.toml` (git-ignored):\n"
        "```toml\n[etoro]\napi_key = \"…\"\nuser_key = \"…\"\nenv = \"demo\"        # \"real\" only when ready\n"
        "max_order_usd = 500\nusd_inr = 85\n```\n"
        "   or set `ETORO_API_KEY`, `ETORO_USER_KEY`, `ETORO_ENV` as environment variables.\n"
        "3. Restart the app."
    )


def _order_form(client: EtoroClient) -> None:
    st.subheader("Place a market order")
    with st.form("etoro_order"):
        c1, c2, c3 = st.columns([2, 1, 1])
        symbol = c1.text_input("Symbol (eToro)", value=st.session_state.get("etoro_symbol", "AAPL"))
        side = c2.radio("Side", ["Buy (long)", "Short"], horizontal=False)
        size_mode = c3.radio("Size by", ["USD amount", "Units"])
        c4, c5, c6, c7 = st.columns(4)
        size = c4.number_input("Amount / units", min_value=0.0, value=100.0, step=10.0)
        leverage = c5.number_input("Leverage", min_value=1, max_value=max(1, client.settings.max_leverage), value=1, step=1,
                                   help="Capped by ETORO_MAX_LEVERAGE (default 1 = no leverage)")
        sl = c6.number_input("Stop-loss rate (0 = none)", min_value=0.0, value=0.0, format="%.4f")
        tp = c7.number_input("Take-profit rate (0 = none)", min_value=0.0, value=0.0, format="%.4f")
        confirm_real = True
        if client.settings.is_real:
            confirm_real = st.checkbox("I understand this sends a REAL-money order")
        b1, b2 = st.columns(2)
        preview = b1.form_submit_button("🔍 Preview (no order)")
        place = b2.form_submit_button("🚀 Place order", type="primary")

    if not (preview or place):
        return
    st.session_state["etoro_symbol"] = symbol
    if place and not confirm_real:
        st.error("Tick the REAL-money confirmation first.")
        return
    kw = dict(
        amount_usd=size if size_mode == "USD amount" else None,
        units=size if size_mode == "Units" else None,
        short=side == "Short",
        leverage=int(leverage),
        stop_loss=sl or None,
        take_profit=tp or None,
        source="etoro_page",
    )
    with st.spinner("Contacting eToro…"):
        res = client.open_position(symbol, dry_run=not place, **kw)
    (st.success if res.ok else st.error)(res.message)
    if res.price:
        st.caption(f"Price used: {res.price} · exposure ${res.exposure_usd or 0:,.2f} · instrumentId {res.instrument_id}")
    if res.payload:
        with st.expander("Request body"):
            st.json(res.payload)
    if place and res.ok and res.order_id:
        with st.spinner("Waiting for fill…"):
            try:
                info = client.wait_for_order(int(res.order_id), timeout=15)
                st.info(f"Order {res.order_id}: {describe_status(info)}")
            except EtoroError as exc:
                st.warning(f"Order sent; status lookup failed: {exc}")


def _positions(client: EtoroClient) -> None:
    st.subheader("Open positions")
    if st.button("🔄 Refresh positions"):
        st.session_state.pop("etoro_positions", None)
    if "etoro_positions" not in st.session_state:
        try:
            st.session_state["etoro_positions"] = client.positions()
        except EtoroError as exc:
            st.error(str(exc))
            return
    rows = st.session_state["etoro_positions"]
    if not rows:
        st.caption("No open positions.")
        return
    df = pd.DataFrame([{
        "positionID": p.get("positionID"), "instrumentID": p.get("instrumentID"),
        "side": "LONG" if p.get("isBuy") else "SHORT", "units": p.get("units"), "amount $": p.get("amount"),
        "open rate": p.get("openRate"), "leverage": p.get("leverage"), "SL": p.get("stopLossRate"),
        "TP": p.get("takeProfitRate"), "opened": p.get("openDateTime"),
    } for p in rows])
    st.dataframe(df, hide_index=True, use_container_width=True)

    with st.form("etoro_close"):
        ids = [int(p["positionID"]) for p in rows if p.get("positionID") is not None]
        pid = st.selectbox("Position to close", ids)
        part = st.number_input("Units to close (0 = full position)", min_value=0.0, value=0.0)
        ok_real = st.checkbox("I understand this closes a REAL position") if client.settings.is_real else True
        go = st.form_submit_button("✖ Close position")
    if go:
        if not ok_real:
            st.error("Tick the REAL-money confirmation first.")
            return
        inst = next((int(p["instrumentID"]) for p in rows if int(p.get("positionID", -1)) == pid), None)
        res = client.close_position(pid, units=part or None, instrument_id=inst, source="etoro_page")
        (st.success if res.ok else st.error)(res.message)
        st.session_state.pop("etoro_positions", None)


def render_etoro_trading_page() -> None:
    st.title("eToro Trading")
    st.caption("Market orders through the eToro Public API. Every new position passes the StockSight risk gate "
               "(kill switch, per-order and daily limits) and the eToro USD exposure cap. "
               "A placed order is *accepted* first; the fill status is checked right after.")
    client = _client()
    if not client.settings.configured:
        _setup_help()
        return
    _status_bar(client)
    c1, c2 = st.columns([2, 1])
    with c2:
        st.subheader("Quote")
        q = st.text_input("Symbol", value="AAPL", key="etoro_quote_sym")
        if st.button("Get quote"):
            try:
                iid = client.instrument_id(q)
                st.json({"symbol": q.upper(), "instrumentId": iid, **client.rate(iid)})
            except EtoroError as exc:
                st.error(str(exc))
    with c1:
        _order_form(client)
    st.divider()
    _positions(client)
