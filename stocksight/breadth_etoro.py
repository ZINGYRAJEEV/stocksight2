"""Compute NASDAQ-100 market breadth (% of stocks above 50-day SMA).

Supports two data sources:
  compute_ndx_breadth_yahoo()  — batch yfinance download, no keys needed, fast (~5s)
  compute_ndx_breadth_etoro()  — eToro candles API, requires API keys, slower (~1-2 min)
"""

from __future__ import annotations

from typing import Any, Callable, Optional, Tuple

# NASDAQ-100 component tickers (approximate composition, stable core)
NDX_100: list[str] = [
    "AAPL", "MSFT", "NVDA", "AMZN", "META", "GOOGL", "GOOG", "TSLA", "AVGO", "COST",
    "NFLX", "AMD", "TMUS", "QCOM", "INTU", "CSCO", "PEP", "ADBE", "AMAT", "TXN",
    "AMGN", "ISRG", "MU", "HON", "BKNG", "VRTX", "REGN", "PANW", "ADI", "KLAC",
    "LRCX", "SNPS", "MDLZ", "CRWD", "CDNS", "GILD", "CEG", "KDP", "CTAS", "MELI",
    "ORLY", "PYPL", "WDAY", "MNST", "FAST", "DXCM", "PCAR", "MAR", "ROST", "ODFL",
    "IDXX", "GEHC", "TTD", "NXPI", "MCHP", "FTNT", "BKR", "PAYX", "CSGP", "ON",
    "BIIB", "ROP", "ANSS", "DLTR", "MDB", "ZS", "DDOG", "EXC", "XEL", "VRSK",
    "CPRT", "ILMN", "CDW", "AEP", "SIRI", "VRSN", "TEAM", "APP", "ARM", "PLTR",
    "DASH", "RIVN", "COIN", "RBLX", "SNOW", "ABNB", "ZM", "OKTA", "DOCU", "LULU",
    "GFS", "FANG", "TTD", "SPLK", "MRVL", "PSTG", "WBD", "LCID", "PDD", "SMCI",
]
# De-duplicate while preserving order
_seen: set = set()
NDX_100 = [s for s in NDX_100 if not (_seen.add(s) or s in _seen - {s})]  # type: ignore[misc]
NDX_100 = list(dict.fromkeys(NDX_100))  # clean deduplicate


def compute_ndx_breadth_etoro(
    client: Any,
    *,
    n_bars: int = 55,
    progress_cb: Optional[Callable[[int, int, str], None]] = None,
) -> Tuple[Optional[float], dict]:
    """Fetch daily closes for NDX-100 from eToro and return % of stocks above 50d SMA.

    Args:
        client: EtoroClient instance.
        n_bars: Number of daily bars to fetch per ticker (need ≥51 for SMA-50).
        progress_cb: Optional callback(current_index, total, ticker_symbol).

    Returns:
        (breadth_pct, details) where details has keys above/below/failed/total.
        breadth_pct is None when fewer than 10 tickers succeed.
    """
    import pandas as pd  # noqa: F401 — confirm pandas available

    above = 0
    below = 0
    failed = 0
    tickers = NDX_100
    total = len(tickers)

    for i, sym in enumerate(tickers):
        if progress_cb:
            progress_cb(i + 1, total, sym)
        try:
            df = client.candles(sym, interval="OneDay", count=n_bars)
            if df is None or len(df) < 51:
                failed += 1
                continue
            closes = df["Close"].dropna()
            if len(closes) < 51:
                failed += 1
                continue
            current = float(closes.iloc[-1])
            sma50 = float(closes.rolling(50).mean().iloc[-1])
            if current > sma50:
                above += 1
            else:
                below += 1
        except Exception:
            failed += 1

    total_valid = above + below
    breadth_pct = (above / total_valid * 100.0) if total_valid >= 10 else None
    return breadth_pct, {"above": above, "below": below, "failed": failed, "total": total}


def compute_ndx_breadth_yahoo(
    *,
    progress_cb: Optional[Callable[[int, int, str], None]] = None,
) -> Tuple[Optional[float], dict]:
    """Fetch NDX-100 closes from Yahoo Finance (batch) and return % above 50d SMA.

    Uses a single yfinance.download() call for all tickers — typically completes in ~5-10 s.

    Returns:
        (breadth_pct, details) where details has keys above/below/failed/total.
        breadth_pct is None when fewer than 10 tickers succeed.
    """
    import pandas as pd
    import yfinance as yf

    tickers = NDX_100
    total = len(tickers)

    if progress_cb:
        progress_cb(0, total, "downloading…")

    try:
        raw = yf.download(tickers, period="3mo", progress=False, auto_adjust=True)
    except Exception:
        return None, {"above": 0, "below": 0, "failed": total, "total": total}

    # yfinance returns MultiIndex columns (metric, ticker) for multi-ticker downloads
    if isinstance(raw.columns, pd.MultiIndex):
        closes_df: pd.DataFrame = raw["Close"]
    else:
        closes_df = raw[["Close"]].rename(columns={"Close": tickers[0]})

    above = 0
    below = 0
    failed = 0

    for i, sym in enumerate(tickers):
        if progress_cb:
            progress_cb(i + 1, total, sym)
        try:
            if sym not in closes_df.columns:
                failed += 1
                continue
            series = closes_df[sym].dropna()
            if len(series) < 51:
                failed += 1
                continue
            current = float(series.iloc[-1])
            sma50 = float(series.rolling(50).mean().iloc[-1])
            if current > sma50:
                above += 1
            else:
                below += 1
        except Exception:
            failed += 1

    total_valid = above + below
    breadth_pct = (above / total_valid * 100.0) if total_valid >= 10 else None
    return breadth_pct, {"above": above, "below": below, "failed": failed, "total": total}
