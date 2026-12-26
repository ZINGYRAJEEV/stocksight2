"""
AI-Powered 7-Step Corporate Analysis Page.

Fetches 5-year financial data automatically via yfinance, then uses Claude API
to run all 7 steps (Business Understanding → Management Audit → Growth Triggers →
Competitive Moat → Risk Map → Valuation Scenarios → Forensic Audit) for any ticker.
"""
from __future__ import annotations

import os
import textwrap
from datetime import datetime
from typing import Optional

import numpy as np
import pandas as pd
import streamlit as st
import yfinance as yf

try:
    import anthropic as _anthropic_mod
    _ANTHROPIC_OK = True
except ImportError:
    _ANTHROPIC_OK = False


# ── helpers ───────────────────────────────────────────────────────────────────

def _fmt_num(val, is_india: bool = False) -> str:
    """Format raw absolute value → human-readable with currency label."""
    if val is None or (isinstance(val, float) and np.isnan(val)):
        return "N/A"
    try:
        v = float(val)
    except (TypeError, ValueError):
        return "N/A"
    if is_india:
        cr = v / 1e7
        if abs(cr) >= 1000:
            return f"₹{cr/100:.1f}K Cr"
        return f"₹{cr:.1f} Cr"
    else:
        if abs(v) >= 1e12:
            return f"${v/1e12:.2f}T"
        if abs(v) >= 1e9:
            return f"${v/1e9:.2f}B"
        if abs(v) >= 1e6:
            return f"${v/1e6:.1f}M"
        return f"${v:,.0f}"


def _pct(a, b) -> str:
    try:
        return f"{(float(a)/float(b)-1)*100:+.1f}%"
    except Exception:
        return "N/A"


def _ratio(a, b) -> str:
    try:
        r = float(a) / float(b)
        return f"{r:.2f}x"
    except Exception:
        return "N/A"


@st.cache_data(ttl=86_400, show_spinner=False)
def _fetch_yf_data(ticker: str) -> dict:
    """Fetch all yfinance data for the ticker; cached 24 h."""
    tk = yf.Ticker(ticker)
    out: dict = {}

    try:
        out["info"] = tk.info or {}
    except Exception:
        out["info"] = {}

    for attr in ("financials", "quarterly_financials",
                 "balance_sheet", "quarterly_balance_sheet",
                 "cashflow", "quarterly_cashflow"):
        try:
            df = getattr(tk, attr)
            out[attr] = df if isinstance(df, pd.DataFrame) and not df.empty else pd.DataFrame()
        except Exception:
            out[attr] = pd.DataFrame()

    try:
        hist = tk.history(period="2y")
        out["history"] = hist if not hist.empty else pd.DataFrame()
    except Exception:
        out["history"] = pd.DataFrame()

    try:
        recs = tk.recommendations
        out["recommendations"] = recs if isinstance(recs, pd.DataFrame) and not recs.empty else pd.DataFrame()
    except Exception:
        out["recommendations"] = pd.DataFrame()

    return out


def _build_pl_table(fin: pd.DataFrame, is_india: bool) -> str:
    """Build 5-year P&L markdown table from yfinance financials DataFrame."""
    if fin.empty:
        return "_No P&L data available from Yahoo Finance._"

    # ordered pairs: first match wins (aliases listed after primary key)
    rows_wanted = [
        ("Operating Revenue", "Revenue"),
        ("Total Revenue", "Revenue"),
        ("Gross Profit", "Gross Profit"),
        ("Operating Income", "Operating Income"),
        ("Normalized EBITDA", "EBITDA"),
        ("EBIT", "EBIT"),
        ("Net Income", "Net Income"),
    ]
    cols = fin.columns[:5]
    years = [str(c.year) for c in cols]

    lines = ["| Metric | " + " | ".join(years) + " |"]
    lines.append("|--------|" + "---------|" * len(years))

    seen_labels: set[str] = set()
    for src_key, label in rows_wanted:
        if src_key in fin.index and label not in seen_labels:
            vals = [_fmt_num(fin.loc[src_key, c], is_india) for c in cols]
            lines.append(f"| {label} | " + " | ".join(vals) + " |")
            seen_labels.add(label)

    return "\n".join(lines)


def _build_bs_table(bs: pd.DataFrame, is_india: bool) -> str:
    if bs.empty:
        return "_No balance sheet data._"

    rows_wanted = [
        ("Total Assets", "Total Assets"),
        ("Total Debt", "Total Debt"),
        ("Net Debt", "Net Debt"),
        ("Common Stock Equity", "Equity"),
        ("Stockholders Equity", "Equity"),
        ("Cash Cash Equivalents And Short Term Investments", "Cash & ST Investments"),
        ("Cash And Cash Equivalents", "Cash"),
        ("Current Assets", "Current Assets"),
        ("Current Liabilities", "Current Liabilities"),
        ("Working Capital", "Working Capital"),
    ]
    cols = bs.columns[:5]
    years = [str(c.year) for c in cols]

    lines = ["| Metric | " + " | ".join(years) + " |"]
    lines.append("|--------|" + "---------|" * len(years))

    seen_labels: set[str] = set()
    for src_key, label in rows_wanted:
        if src_key in bs.index and label not in seen_labels:
            vals = [_fmt_num(bs.loc[src_key, c], is_india) for c in cols]
            lines.append(f"| {label} | " + " | ".join(vals) + " |")
            seen_labels.add(label)

    return "\n".join(lines)


def _build_cf_table(cf: pd.DataFrame, is_india: bool) -> str:
    if cf.empty:
        return "_No cash flow data._"

    rows_wanted = {
        "Operating Cash Flow": "Operating CF",
        "Capital Expenditure": "CapEx",
        "Free Cash Flow": "Free CF",
    }
    cols = cf.columns[:5]
    years = [str(c.year) for c in cols]

    lines = ["| Metric | " + " | ".join(years) + " |"]
    lines.append("|--------|" + "---------|" * len(years))

    for src_key, label in rows_wanted.items():
        if src_key in cf.index:
            vals = [_fmt_num(cf.loc[src_key, c], is_india) for c in cols]
            lines.append(f"| {label} | " + " | ".join(vals) + " |")

    return "\n".join(lines)


def _build_quarterly_table(qf: pd.DataFrame, is_india: bool) -> str:
    if qf.empty:
        return "_No quarterly data._"

    cols = qf.columns[:4]
    quarters = [f"Q{c.quarter} {c.year}" for c in cols]

    lines = ["| Metric | " + " | ".join(quarters) + " |"]
    lines.append("|--------|" + "---------|" * len(cols))

    for src_key, label in [("Total Revenue", "Revenue"), ("Net Income", "Net Income"),
                            ("Gross Profit", "Gross Profit"), ("Operating Income", "EBIT")]:
        if src_key in qf.index:
            vals = [_fmt_num(qf.loc[src_key, c], is_india) for c in cols]
            lines.append(f"| {label} | " + " | ".join(vals) + " |")

    return "\n".join(lines)


def _key_ratios(info: dict, is_india: bool) -> str:
    currency = "₹" if is_india else "$"
    items = [
        ("CMP", f"{currency}{info.get('currentPrice', info.get('regularMarketPrice', 'N/A'))}"),
        ("Market Cap", _fmt_num(info.get("marketCap"), is_india)),
        ("52W High", f"{currency}{info.get('fiftyTwoWeekHigh', 'N/A')}"),
        ("52W Low", f"{currency}{info.get('fiftyTwoWeekLow', 'N/A')}"),
        ("P/E (TTM)", f"{info.get('trailingPE', 'N/A')}"),
        ("Forward P/E", f"{info.get('forwardPE', 'N/A')}"),
        ("P/B", f"{info.get('priceToBook', 'N/A')}"),
        ("EV/EBITDA", f"{info.get('enterpriseToEbitda', 'N/A')}"),
        ("ROE %", f"{round(info.get('returnOnEquity', 0)*100, 1)}%" if info.get("returnOnEquity") else "N/A"),
        ("ROA %", f"{round(info.get('returnOnAssets', 0)*100, 1)}%" if info.get("returnOnAssets") else "N/A"),
        ("Debt/Equity", f"{info.get('debtToEquity', 'N/A')}"),
        ("Current Ratio", f"{info.get('currentRatio', 'N/A')}"),
        ("Profit Margin %", f"{round(info.get('profitMargins', 0)*100, 1)}%" if info.get("profitMargins") else "N/A"),
        ("Revenue Growth (YoY)", f"{round(info.get('revenueGrowth', 0)*100, 1)}%" if info.get("revenueGrowth") else "N/A"),
        ("EPS (TTM)", f"{info.get('trailingEps', 'N/A')}"),
        ("Dividend Yield", f"{round(info.get('dividendYield', 0)*100, 2)}%" if info.get("dividendYield") else "None"),
        ("Promoter/Insider Hold %", f"{round(info.get('heldPercentInsiders', 0)*100, 1)}%" if info.get("heldPercentInsiders") else "N/A"),
        ("Institutional Hold %", f"{round(info.get('heldPercentInstitutions', 0)*100, 1)}%" if info.get("heldPercentInstitutions") else "N/A"),
        ("Beta", f"{info.get('beta', 'N/A')}"),
        ("Float Shares", _fmt_num(info.get("floatShares"), is_india)),
    ]
    return "\n".join(f"- **{k}**: {v}" for k, v in items)


def _build_data_context(data: dict, ticker: str, is_india: bool) -> str:
    info = data.get("info", {})
    name = info.get("longName") or info.get("shortName") or ticker
    sector = info.get("sector", "N/A")
    industry = info.get("industry", "N/A")
    desc = (info.get("longBusinessSummary") or "")[:800]

    pl  = _build_pl_table(data["financials"],        is_india)
    bs  = _build_bs_table(data["balance_sheet"],     is_india)
    cf  = _build_cf_table(data["cashflow"],          is_india)
    qpl = _build_quarterly_table(data["quarterly_financials"], is_india)
    krs = _key_ratios(info, is_india)

    recs_df = data.get("recommendations", pd.DataFrame())
    recs_str = "No recent analyst data."
    if isinstance(recs_df, pd.DataFrame) and not recs_df.empty:
        last = recs_df.head(5)
        recs_str = last.to_string(index=True)

    today = datetime.today().strftime("%d %b %Y")
    currency_note = "Currency: INR (₹). Values shown in Crores (Cr) for India." if is_india \
        else "Currency: USD ($). Values in Billions (B) or Millions (M)."

    return textwrap.dedent(f"""
    ═══════════════════════════════════════════════════════
    AUTO-FETCHED FINANCIAL DATA — {today}
    Ticker: {ticker} | {currency_note}
    ═══════════════════════════════════════════════════════

    COMPANY OVERVIEW
    Name     : {name}
    Sector   : {sector}
    Industry : {industry}
    Business : {desc}

    ───────────────────────────────────────────────────────
    KEY RATIOS (LIVE)
    ───────────────────────────────────────────────────────
    {krs}

    ───────────────────────────────────────────────────────
    5-YEAR ANNUAL P&L
    ───────────────────────────────────────────────────────
    {pl}

    ───────────────────────────────────────────────────────
    5-YEAR BALANCE SHEET
    ───────────────────────────────────────────────────────
    {bs}

    ───────────────────────────────────────────────────────
    5-YEAR CASH FLOW
    ───────────────────────────────────────────────────────
    {cf}

    ───────────────────────────────────────────────────────
    LAST 4 QUARTERS (P&L)
    ───────────────────────────────────────────────────────
    {qpl}

    ───────────────────────────────────────────────────────
    ANALYST RECOMMENDATIONS (last 5)
    ───────────────────────────────────────────────────────
    {recs_str}
    """).strip()


def _build_analysis_prompt(data_ctx: str, ticker: str, name: str,
                            user_notes: str, is_india: bool) -> str:
    currency = "₹ Cr" if is_india else "$M"
    mkt = "Indian (NSE)" if is_india else "US"
    notes_block = f"\n\nANALYST NOTES (user-provided):\n{user_notes}" if user_notes.strip() else ""

    return textwrap.dedent(f"""
    You are an institutional equity analyst specializing in {mkt} markets.
    You have been given AUTOMATICALLY FETCHED financial data below.
    Your task: execute a complete 7-step corporate analysis on this company.

    RULES (do not break any):
    - Use ONLY the data provided below. Do not access the internet.
    - Quantify EVERY qualitative claim with exact numbers from the data.
    - "High-level summaries without numbers are unacceptable."
    - If a data point is not in the fetched data, write "Not Disclosed in available data."
    - Do NOT estimate numbers that are not in the data — flag them explicitly.
    - Work through ALL 7 steps in order. Do not skip or combine any step.
    - Each step must have a clearly labelled header (## STEP N — TITLE).
    - For India stocks: express monetary values in ₹ Crores.
    - For US stocks: express monetary values in $M or $B.

    {data_ctx}{notes_block}

    ══════════════════════════════════════════════════
    BEGIN 7-STEP ANALYSIS FOR: {name} ({ticker})
    ══════════════════════════════════════════════════

    ## STEP 1 — BUSINESS & REVENUE STREAM UNDERSTANDING

    1a. Revenue Deconstruction
    Build a table from the 5-year P&L showing each year's Revenue, Gross Profit,
    Operating Income, and Net Income. Calculate YoY growth % for each metric.
    Identify: What is the gross margin trend? Is the business expanding or compressing margins?

    1b. Business Quality Assessment
    - Classify the business: Is it asset-light or capital-intensive?
    - Is revenue predictable (subscription, B2B institutional) or lumpy (project-based, commodity)?
    - Working capital trap check: Calculate DSO proxy using (Receivables / Revenue × 365) if data allows.
      Flag if DSO is expanding significantly.

    1c. Balance Sheet Strength
    - Calculate Net Debt = Total Debt - Cash
    - Calculate Net Debt / EBITDA (use the most recent year)
    - Is the company self-funding growth or dependent on external capital?

    1d. Cash Conversion Quality
    - Calculate OCF / Net Income ratio for each of the last 5 years.
    - Flag any year where this ratio < 0.6x as "Earnings Quality Risk."
    - What is the Free Cash Flow trend?

    ---

    ## STEP 2 — MANAGEMENT INTEGRITY & GUIDANCE VS. DELIVERY AUDIT

    2a. Insider / Promoter Ownership
    - State the insider/promoter holding percentage from the data.
    - Has it been rising or falling? (Use whatever data is available.)
    - Comment on institutional holding % as a signal of conviction.

    2b. Capital Allocation Track Record
    - Has the company been generating positive Free Cash Flow?
    - Has it been paying dividends, buying back stock, or reinvesting?
    - Any visible signs of capital misallocation (acquisitions at rich multiples,
      CapEx that hasn't resulted in revenue growth)?

    2c. Management Verdict
    Rate management on: Trustworthy / Caution / Blacklist — with specific justification
    based on the financial data patterns observed.

    ---

    ## STEP 3 — GROWTH TRIGGERS & CATALYST ANALYSIS

    3a. Historical Growth Trajectory
    Calculate 3-year Revenue CAGR and 3-year Net Income CAGR from the available annual data.
    Is the company accelerating or decelerating?

    3b. Margin Evolution
    Track Gross Margin %, Operating Margin %, and Net Margin % over the full 5-year period.
    Identify: expanding moat (rising margins) or structural compression?

    3c. Earnings Quality Signal
    Use the quarterly data to check for QoQ sequential trends:
    - Is revenue growing quarter over quarter in the last 4 quarters?
    - Is profitability improving or deteriorating at the quarterly level?

    3d. Forward Growth Levers (derive from business model context)
    Based on the sector, industry, and financial trajectory — identify 2-3 plausible
    growth levers. Mark each: "Supported by data" or "Requires management confirmation."

    ---

    ## STEP 4 — COMPETITIVE DYNAMICS & MOAT ASSESSMENT

    4a. Profitability Moat Signals
    - ROE % and ROA % — are they above or below typical industry averages?
    - Consistently high ROE with low debt = capital-efficient moat.
    - Consistently falling ROE = competitive pressure or over-leverage.

    4b. Pricing Power Proxy
    - Has Gross Margin stayed stable or risen while revenue grew? → Pricing power exists.
    - Has Gross Margin compressed despite revenue growth? → Pricing pressure from competitors.

    4c. Financial Moat Rating
    Rate on 4 dimensions with supporting data:
    - Switching Cost: High / Medium / Low (evidence?)
    - Pricing Power: Demonstrated / Moderate / Weak
    - Capital Efficiency (ROE): Strong / Average / Weak
    - Balance Sheet Fortress: Yes / Borderline / Leveraged

    Overall Moat Rating: Strong / Moderate / Weak — one-paragraph justification.

    ---

    ## STEP 5 — REGULATORY & OPERATIONAL RISK MAPPING

    Build a structured risk table with 6 risk classes. For each risk, state:
    Likelihood (H/M/L) | Potential Revenue Impact | Mitigation Signal (if any in data)

    Risk classes to cover:
    1. Financial Leverage Risk — Net Debt/EBITDA > 3x is High risk
    2. Earnings Quality Risk — OCF/Net Income < 0.6x is High risk
    3. Margin Compression Risk — Gross margin trend falling
    4. Growth Deceleration Risk — Revenue CAGR slowing materially
    5. Valuation Risk — Forward P/E vs. growth rate (PEG-like check)
    6. Concentration / Sector Risk — based on the business description

    After the table, state: "Top 2 risks that could impair the investment thesis."

    ---

    ## STEP 6 — MULTI-SCENARIO VALUATION MODEL

    Use the financial data to anchor three valuation scenarios.
    Methodology: use P/E or EV/EBITDA — state which is more appropriate for this sector and why.

    6a. Base Assumptions Table
    | Driver | Bear Case | Base Case | Bull Case |
    Define specific assumptions for: Revenue Growth, Operating Margin, Net Margin, P/E or EV multiple.

    6b. 3-Year Forward P&L Projection
    Project FY+1 / FY+2 / FY+3 for Revenue, Operating Income, Net Income, EPS.

    | Metric ({currency}) | FY+1 Bear | FY+1 Base | FY+1 Bull |
    | FY+2 Bear | FY+2 Base | FY+2 Bull |
    | FY+3 Bear | FY+3 Base | FY+3 Bull |

    6c. Implied Valuation
    | Scenario | Implied Fair Value (per share) | Upside / Downside vs CMP | Weight |
    | Bear | | | 20% |
    | Base | | | 60% |
    | Bull | | | 20% |
    | **Weighted Target** | | | 100% |

    6d. Downside Floor Statement
    "In the Bear Case, the maximum expected drawdown from CMP is ___%,
    assuming [state worst-case assumption]."

    ---

    ## STEP 7 — FORENSIC ACCOUNTING AUDIT & FINAL VERDICT

    7a. Red Flag Scan (5-year table)
    | Test | FY(n-4) | FY(n-3) | FY(n-2) | FY(n-1) | Latest | Status |
    Include:
    - Net Income Growth %
    - Operating Cash Flow Growth %
    - OCF / Net Income (flag < 0.6x)
    - Debt/Equity trend
    - CapEx / Revenue % (flag if rising without revenue growth)

    7b. Earnings Quality Summary
    - Is there systematic divergence between reported profit and cash generation?
    - Any abnormal balance sheet expansion (assets growing faster than revenue)?

    7c. Beginner Explanation
    In 3-5 plain sentences: explain how this company makes money, as if explaining
    to someone who has never read a financial statement.

    7d. FINAL INVESTMENT SUMMARY

    ```
    COMPANY     : {name}
    TICKER      : {ticker}
    CMP         : [state from data]
    TARGET PRICE: [weighted from Step 6]
    UPSIDE      : [%]
    HORIZON     : 18–24 months

    INVESTMENT THESIS (3 bullets):
    •
    •
    •

    KEY RISKS (3 bullets):
    •
    •
    •

    SCORECARD:
    Management Quality  : Trustworthy / Caution / Blacklist
    Competitive Moat    : Strong / Moderate / Weak
    Earnings Quality    : Clean / Watch / Red Flag
    Valuation           : Attractive / Fair / Expensive
    Financial Health    : Strong / Adequate / Stressed

    VERDICT          : BUY / HOLD / AVOID
    CONFIDENCE       : High / Medium / Low
    RE-EVALUATE WHEN : [state one specific trigger]

    ⚠ This is AI-assisted research. All numbers must be verified against
      original filings before any capital allocation decision.
      Final judgment rests with the human analyst.
    ```
    """).strip()


# ── main page ─────────────────────────────────────────────────────────────────

def render_corporate_analysis_page() -> None:
    try:
        from ui_components import inject_css, safe_set_page_config
        inject_css()
    except Exception:
        pass

    st.title("🔬 AI Corporate Analysis (7-Step)")
    st.caption(
        "Enter any ticker — the app auto-fetches 5-year financials and runs "
        "a full institutional-grade analysis using Claude AI."
    )

    # ── API key ───────────────────────────────────────────────────────────────
    api_key: Optional[str] = None
    try:
        api_key = st.secrets.get("anthropic_api_key") or st.secrets.get("ANTHROPIC_API_KEY")
    except Exception:
        pass

    if not api_key:
        api_key = os.environ.get("ANTHROPIC_API_KEY", "")

    if not _ANTHROPIC_OK:
        st.error("anthropic package not installed. Run: pip install anthropic")
        return

    # ── Inputs ────────────────────────────────────────────────────────────────
    with st.sidebar:
        st.markdown("### Analysis Settings")
        ticker_raw = st.text_input(
            "Ticker symbol",
            placeholder="e.g. BETADRUGS or NVDA",
            help="For India (NSE): enter without .NS — it's added automatically.\n"
                 "For US: enter as-is (NVDA, META, AAPL).",
        ).strip().upper()

        market = st.radio("Market", ["India (NSE)", "US / Global"], horizontal=True)
        is_india = market.startswith("India")

        ticker = (ticker_raw + ".NS") if is_india and ticker_raw and not ticker_raw.endswith(".NS") \
            else ticker_raw

        st.divider()
        user_notes = st.text_area(
            "Optional: analyst notes / concall highlights",
            placeholder="Paste any recent concall quotes, management guidance, "
                        "or news items here. Claude will incorporate these into the analysis.",
            height=150,
        )

        if not api_key:
            api_key = st.text_input(
                "Claude API key",
                type="password",
                help="Get one at console.anthropic.com. "
                     "Or add anthropic_api_key to .streamlit/secrets.toml.",
            ).strip()

        model_choice = st.selectbox(
            "Claude model",
            ["claude-opus-4-5", "claude-sonnet-4-5", "claude-haiku-4-5"],
            index=1,
            help="Opus = most detailed. Sonnet = balanced speed+quality. Haiku = fastest."
        )

        run_btn = st.button("🚀 Run Full Analysis", type="primary",
                            disabled=not ticker_raw or not api_key)

    if not ticker_raw:
        st.info("Enter a ticker in the sidebar to begin.")
        _show_how_it_works()
        return

    if not api_key:
        st.warning("Add your Claude API key in the sidebar to run the analysis.")
        return

    # ── Fetch data ────────────────────────────────────────────────────────────
    if run_btn or st.session_state.get("_corp_last_ticker") == ticker:
        st.session_state["_corp_last_ticker"] = ticker

        with st.spinner(f"Fetching financial data for **{ticker}** from Yahoo Finance..."):
            data = _fetch_yf_data(ticker)

        info = data.get("info", {})
        name = info.get("longName") or info.get("shortName") or ticker
        cmp_val = info.get("currentPrice") or info.get("regularMarketPrice")
        currency_sym = "₹" if is_india else "$"

        # Header metrics
        col1, col2, col3, col4 = st.columns(4)
        col1.metric("Company", name[:30])
        col2.metric("CMP", f"{currency_sym}{cmp_val}" if cmp_val else "N/A")
        col3.metric("Sector", info.get("sector", "N/A")[:20])
        col4.metric("Market Cap", _fmt_num(info.get("marketCap"), is_india))

        st.divider()

        # ── Build context + prompt ─────────────────────────────────────────
        data_ctx = _build_data_context(data, ticker, is_india)
        prompt   = _build_analysis_prompt(data_ctx, ticker, name, user_notes, is_india)

        # Expandable raw data view
        with st.expander("📊 View raw data fetched", expanded=False):
            st.code(data_ctx, language="markdown")

        # ── Claude streaming ───────────────────────────────────────────────
        st.markdown("### 🤖 AI Analysis — 7 Steps")
        st.caption(
            f"Running on **{model_choice}** · "
            "Results stream live as Claude generates them."
        )

        output_placeholder = st.empty()
        full_text = ""

        try:
            client = _anthropic_mod.Anthropic(api_key=api_key)

            with client.messages.stream(
                model=model_choice,
                max_tokens=8192,
                messages=[{"role": "user", "content": prompt}],
            ) as stream:
                for chunk in stream.text_stream:
                    full_text += chunk
                    output_placeholder.markdown(full_text + "▌")

            output_placeholder.markdown(full_text)

            # Save to session for re-render without re-running
            st.session_state["_corp_analysis_result"] = full_text
            st.session_state["_corp_analysis_ticker"] = ticker
            st.session_state["_corp_analysis_name"] = name

            # Download button
            st.divider()
            st.download_button(
                "⬇️ Download Analysis (Markdown)",
                data=f"# AI Corporate Analysis: {name} ({ticker})\n\n{full_text}",
                file_name=f"{ticker}_analysis_{datetime.today().strftime('%Y%m%d')}.md",
                mime="text/markdown",
            )

        except _anthropic_mod.AuthenticationError:
            st.error("Invalid Claude API key. Check your key at console.anthropic.com.")
        except _anthropic_mod.RateLimitError:
            st.error("Claude rate limit hit. Wait a moment and try again.")
        except Exception as e:
            st.error(f"Analysis failed: {e}")

    elif st.session_state.get("_corp_analysis_ticker") == ticker and \
            st.session_state.get("_corp_analysis_result"):
        # Show cached result without re-running
        cached_name = st.session_state.get("_corp_analysis_name", ticker)
        st.info(f"Showing cached analysis for **{cached_name}**. Click 'Run Full Analysis' to refresh.")
        st.markdown(st.session_state["_corp_analysis_result"])
        st.download_button(
            "⬇️ Download Analysis (Markdown)",
            data=f"# AI Corporate Analysis: {cached_name} ({ticker})\n\n"
                 + st.session_state["_corp_analysis_result"],
            file_name=f"{ticker}_analysis_{datetime.today().strftime('%Y%m%d')}.md",
            mime="text/markdown",
        )
    else:
        with st.spinner(f"Fetching financial data for **{ticker}** from Yahoo Finance..."):
            data = _fetch_yf_data(ticker)
        info = data.get("info", {})
        name = info.get("longName") or info.get("shortName") or ticker
        cmp_val = info.get("currentPrice") or info.get("regularMarketPrice")
        currency_sym = "₹" if is_india else "$"

        col1, col2, col3, col4 = st.columns(4)
        col1.metric("Company", name[:30])
        col2.metric("CMP", f"{currency_sym}{cmp_val}" if cmp_val else "N/A")
        col3.metric("Sector", info.get("sector", "N/A")[:20])
        col4.metric("Market Cap", _fmt_num(info.get("marketCap"), is_india))

        with st.expander("📊 View fetched data", expanded=False):
            st.code(_build_data_context(data, ticker, is_india), language="markdown")

        st.info("Click **Run Full Analysis** in the sidebar to generate the AI report.")


def _show_how_it_works() -> None:
    with st.expander("ℹ️ How it works", expanded=True):
        st.markdown("""
**What gets automated:**
| Step | What Claude does | Data source |
|------|-----------------|-------------|
| 1 · Business Understanding | Deconstructs revenue, margins, cash conversion | Yahoo Finance 5-yr P&L |
| 2 · Management Audit | Scores promoter holding, capital allocation, FCF trend | Yahoo Finance |
| 3 · Growth Triggers | Calculates 3-yr CAGR, margin trajectory, QoQ trend | Yahoo Finance quarterly |
| 4 · Competitive Moat | ROE, pricing power proxy, moat rating | Yahoo Finance ratios |
| 5 · Risk Map | 6-class risk table with H/M/L ratings | Derived from financials |
| 6 · Valuation Model | Bear/Base/Bull scenarios, weighted target price | Forward projections |
| 7 · Forensic Audit | OCF/NP ratio, red flag scan, final verdict | Cash flow statement |

**To enhance Steps 2 & 3:** paste recent concall quotes or news in the
"Analyst notes" box in the sidebar — Claude will incorporate them.

**API key:** Add `anthropic_api_key = "sk-ant-..."` to `.streamlit/secrets.toml`
to avoid entering it every session.
        """)
