"""
US market data provider for the systematic position-trading engine.

Yahoo (yfinance) with a local CSV cache.  Cached files older than `max_age_hours`
are refreshed; if the refresh fails the stale cache is returned and the reason is
recorded in `last_warnings` so callers can surface it instead of hiding it.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Optional

import pandas as pd
import yfinance as yf

COLUMNS = ["Open", "High", "Low", "Close", "Volume"]

# ── Session-state helpers ──────────────────────────────────────────────────────

def session_state(now_et: Optional[pd.Timestamp] = None) -> str:
    """Return 'open', 'near_close', or 'closed' for the current ET moment.

    - 'open'       : 09:30-15:30 ET on a weekday — today's Yahoo bar is a partial
                     intraday bar and must NOT be used as a close.
    - 'near_close' : 15:30-16:10 ET on a weekday — close estimate is acceptable for
                     the 10-minute near-close execution protocol.
    - 'closed'     : before 09:30, after 16:10 ET, or weekend.
    """
    if now_et is None:
        now_et = pd.Timestamp.now(tz="America/New_York")
    if now_et.dayofweek >= 5:
        return "closed"
    t_min = now_et.hour * 60 + now_et.minute
    if t_min < 9 * 60 + 30 or t_min >= 16 * 60 + 10:
        return "closed"
    if t_min >= 15 * 60 + 30:
        return "near_close"
    return "open"


def _maybe_drop_today(hist: pd.DataFrame, state: str, near_close_ok: bool = False) -> pd.DataFrame:
    """Drop today's bar when the session is still open and near-close mode is off.

    Yahoo appends a partial intraday bar for the current session while the market
    is open.  Treating that as a close causes the wrong signal and corrupts the
    paper account (re-running the same date is a no-op, so the real close is
    never used).  Dropping the bar here forces the engine to use yesterday's
    confirmed close until the session is finished.
    """
    if state != "open" or near_close_ok:
        return hist
    today = pd.Timestamp.today().normalize()
    if not hist.empty and hist.index.max() >= today:
        return hist[hist.index < today]
    return hist


def normalize_us_history(hist: pd.DataFrame) -> pd.DataFrame:
    """Daily OHLCV with a tz-naive, date-normalized, sorted, de-duplicated index."""
    if hist is None or hist.empty:
        return pd.DataFrame(columns=COLUMNS)
    out = hist.copy()
    if isinstance(out.columns, pd.MultiIndex):
        out.columns = out.columns.get_level_values(0)
    out.index = pd.to_datetime(out.index, utc=True).tz_localize(None).normalize()
    out = out[~out.index.duplicated(keep="last")].sort_index()
    for col in COLUMNS:
        if col not in out.columns:
            out[col] = float("nan")
        out[col] = pd.to_numeric(out[col], errors="coerce")
    return out[COLUMNS]


def _read_cache_file(path: Path) -> Optional[pd.DataFrame]:
    try:
        cached = normalize_us_history(pd.read_csv(path, index_col=0, parse_dates=True))
    except Exception:
        return None
    return cached if not cached.empty else None


class YahooPositionProvider:
    def __init__(self, cache_dir: Optional[Path] = None, max_age_hours: float = 12.0) -> None:
        self.cache_dir = Path(cache_dir) if cache_dir else Path("output") / "position_trading_cache"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.max_age_hours = max_age_hours
        self.last_warnings: list[str] = []

    def _cache_path(self, symbol: str, period: str = "max") -> Path:
        base = symbol.replace("^", "INDEX_")
        # "max" keeps the original file name; other periods get their own file so a
        # short price fetch can never be mistaken for full history.
        return self.cache_dir / (f"{base}.csv" if period == "max" else f"{base}_{period}.csv")

    def _read_cache(self, path: Path) -> Optional[pd.DataFrame]:
        return _read_cache_file(path)

    def fetch(self, symbol: str, period: str = "max", force: bool = False, near_close_ok: bool = False) -> pd.DataFrame:
        """Fetch daily OHLCV for *symbol*.

        While the US session is open the latest bar is a partial intraday bar.
        It is silently dropped unless *near_close_ok* is True (the 15:30-16:10 ET
        near-close execution window).  After the session closes, the cache is
        refreshed once to capture the final close even if it is still within the
        normal max_age_hours window.
        """
        cache_path = self._cache_path(symbol, period)
        today = pd.Timestamp.today().normalize()
        state = session_state()

        cached = self._read_cache(cache_path) if cache_path.exists() else None
        if cached is not None and not force:
            age_hours = (time.time() - cache_path.stat().st_mtime) / 3600.0
            # After close on a weekday: force one refresh if cache pre-dates today's close.
            behind_today = cached.empty or cached.index.max() < today
            post_close_refresh = state == "closed" and today.dayofweek < 5 and behind_today
            if age_hours <= self.max_age_hours and not post_close_refresh:
                return _maybe_drop_today(cached, state, near_close_ok)
        try:
            hist = normalize_us_history(yf.Ticker(symbol).history(period=period, auto_adjust=False))
            if hist.empty:
                raise RuntimeError(f"Yahoo returned no daily data for {symbol}")
        except Exception as exc:
            if cached is not None:
                self.last_warnings.append(f"{symbol}: refresh failed ({exc}); using stale cache")
                return _maybe_drop_today(cached, state, near_close_ok)
            raise RuntimeError(f"Yahoo history failed for {symbol}: {exc}") from exc
        hist.to_csv(cache_path)
        return _maybe_drop_today(hist, state, near_close_ok)


def _session_dates_from_ms(millis: pd.Series) -> pd.Series:
    """Session date of daily bars stamped in epoch milliseconds.

    Polygon/Massive stamps daily bars at 04:00/05:00 UTC (midnight New York) and, since
    Dec 2026, at 02:00 UTC. Converting to New York time would move the 02:00 UTC stamps
    to the previous evening, so the UTC calendar date is used: it is the session date
    for both stamp styles.
    """
    return pd.to_datetime(millis, unit="ms", utc=True).dt.tz_localize(None).dt.normalize()


def load_ohlcv_csv(path: Path) -> pd.DataFrame:
    """Load a daily OHLCV CSV into the engine's format.

    Accepts a Polygon/Massive aggregates CSV (columns t,o,h,l,c,v with t in epoch
    milliseconds or ISO text) or this tool's own cache format (Date,Open,...).
    """
    raw = pd.read_csv(path)
    if raw.empty:
        raise ValueError(f"{path} contains no rows")
    lowered = {str(c).strip().lower(): c for c in raw.columns}
    time_col = next((lowered[k] for k in ("t", "timestamp", "date", "datetime") if k in lowered), raw.columns[0])
    names = {"open": ("o", "open"), "high": ("h", "high"), "low": ("l", "low"),
             "close": ("c", "close"), "volume": ("v", "volume")}
    picked = {}
    for out_col, candidates in names.items():
        found = next((lowered[k] for k in candidates if k in lowered), None)
        if found is None and out_col != "volume":
            raise ValueError(f"{path} is missing a '{out_col}' column (found {list(raw.columns)})")
        picked[out_col.capitalize()] = raw[found] if found is not None else float("nan")
    times = raw[time_col]
    if pd.api.types.is_numeric_dtype(times):
        stamps = _session_dates_from_ms(times)
    else:
        parsed = pd.to_datetime(times)
        if parsed.dt.tz is not None:
            parsed = parsed.dt.tz_convert("America/New_York").dt.tz_localize(None)
        stamps = parsed
    frame = pd.DataFrame(picked)
    frame.index = pd.DatetimeIndex(stamps).normalize()
    return normalize_us_history(frame)


class PolygonPositionProvider:
    """Daily bars from Polygon.io (now Massive) aggregates, split-adjusted, cached on disk.

    The API key comes from POLYGON_API_KEY or MASSIVE_API_KEY (environment or .env) and
    is sent in an Authorization header, so it never appears in URLs or error text.
    Index data (e.g. "I:NDX") needs an Indices plan; ETFs need a Stocks plan whose
    history window covers the requested start date.
    """

    DEFAULT_BASE_URL = "https://api.polygon.io"
    MAX_ATTEMPTS = 3

    def __init__(
        self,
        api_key: Optional[str] = None,
        cache_dir: Optional[Path] = None,
        base_url: Optional[str] = None,
        max_age_hours: float = 12.0,
        session=None,
        sleep=time.sleep,
    ) -> None:
        try:
            from dotenv import load_dotenv
            load_dotenv()
        except ImportError:
            pass
        import os

        self._api_key = api_key or os.environ.get("POLYGON_API_KEY") or os.environ.get("MASSIVE_API_KEY") or ""
        self.base_url = (base_url or os.environ.get("POLYGON_BASE_URL") or self.DEFAULT_BASE_URL).rstrip("/")
        self.cache_dir = Path(cache_dir) if cache_dir else Path("output") / "position_trading_cache"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.max_age_hours = max_age_hours
        self.last_warnings: list[str] = []
        self._session = session
        self._sleep = sleep

    @property
    def has_key(self) -> bool:
        return bool(self._api_key)

    def _cache_path(self, symbol: str) -> Path:
        return self.cache_dir / f"POLYGON_{symbol.replace(':', '_').replace('^', 'INDEX_')}.csv"

    def _get(self, url: str, params: Optional[dict] = None) -> dict:
        import requests

        session = self._session or requests
        headers = {"Authorization": f"Bearer {self._api_key}"}
        for attempt in range(1, self.MAX_ATTEMPTS + 1):
            try:
                response = session.get(url, params=params, headers=headers, timeout=30)
            except requests.RequestException as exc:
                raise RuntimeError(f"Polygon request failed: {type(exc).__name__}") from None
            if response.status_code == 429 and attempt < self.MAX_ATTEMPTS:
                self._sleep(min(15.0 * attempt, 60.0))
                continue
            if response.status_code in (401, 403):
                raise RuntimeError(
                    f"Polygon rejected the API key or plan (HTTP {response.status_code}); "
                    "check the key and that your plan covers this ticker and date range"
                )
            if response.status_code != 200:
                raise RuntimeError(f"Polygon returned HTTP {response.status_code}")
            return response.json()
        raise RuntimeError("Polygon rate limit persisted after retries")

    def fetch(self, symbol: str, start: str = "2003-01-01", end: Optional[str] = None, force: bool = False) -> pd.DataFrame:
        if not self.has_key:
            raise RuntimeError("No Polygon API key: set POLYGON_API_KEY (or MASSIVE_API_KEY)")
        cache_path = self._cache_path(symbol)
        if cache_path.exists() and not force:
            age_hours = (time.time() - cache_path.stat().st_mtime) / 3600.0
            if age_hours <= self.max_age_hours:
                cached = _read_cache_file(cache_path)
                if cached is not None:
                    return cached
        end = end or pd.Timestamp.today().strftime("%Y-%m-%d")
        url = f"{self.base_url}/v2/aggs/ticker/{symbol}/range/1/day/{start}/{end}"
        params: Optional[dict] = {"adjusted": "true", "sort": "asc", "limit": 50000}
        rows: list[dict] = []
        for _ in range(50):
            payload = self._get(url, params)
            rows.extend(payload.get("results") or [])
            next_url = payload.get("next_url")
            if not next_url:
                break
            url, params = next_url, None
        if not rows:
            raise RuntimeError(f"Polygon returned no daily bars for {symbol} ({start} to {end})")
        frame = pd.DataFrame(rows)
        stamps = _session_dates_from_ms(frame["t"])
        frame = frame.rename(columns={"o": "Open", "h": "High", "l": "Low", "c": "Close", "v": "Volume"})
        frame.index = pd.DatetimeIndex(stamps).normalize()
        hist = normalize_us_history(frame)
        hist.to_csv(cache_path)
        return hist

