"""Safe strategy execution on eToro: target allocations → reconciled, confirmed orders.

Every automated strategy (NDX v3, Markov, …) must place eToro orders through `rebalance`, which adds
the protections a single `EtoroClient.open_position` call cannot give:

1. **Exposure cap per strategy** — the total target value must be <= `max_strategy_usd`;
   the strategy may only hold its own instruments (`instruments`), and only long, unleveraged.
2. **Idempotent per signal date** — a ledger (risk dir / etoro_strategies/<name>.json) records each
   run; a second run for the same signal date does nothing. Within a run, trades are the *difference*
   between target and what eToro actually holds, so a retry never doubles a position.
3. **Fill confirmation** — every open is looked up until it is Filled (3); partial fills (5),
   rejections (4/10) and timeouts are failures.
4. **Settlement check** — a fill whose settlement type is not the expected one (default REAL,
   i.e. not a CFD) trips the kill switch.
5. **One kill switch with auto-trips** — uses risk_gate's switch. When it is on, only risk-reducing
   trades run. It is tripped automatically on: unexpected settlement, post-trade reconciliation
   mismatch, stale input data, or 2 consecutive failed runs.
6. **Two-source signal confirmation** — the caller states whether the signal computed from eToro's
   own prices agrees with an independent long-history source (Yahoo/Polygon). Not confirmed (False
   or unknown) = reduce-only: exits still run, nothing new is bought. Disagreement does not trip the
   kill switch (it happens on ~5% of days near thresholds); it just waits for the next signal.

Exits always come before entries. Missing data is never treated as a pass.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

try:
    from . import risk_gate
    from .etoro_client import FILLED, PARTIAL, REJECTED, EtoroError, describe_status
except ImportError:
    import risk_gate
    from etoro_client import FILLED, PARTIAL, REJECTED, EtoroError, describe_status

MAX_CONSECUTIVE_FAILURES = 2


@dataclass
class ExecutionPolicy:
    max_strategy_usd: float                    # hard cap on the strategy's total target value
    instruments: tuple[str, ...]               # symbols this strategy owns (and may trade)
    expected_settlement: str = "REAL"          # "REAL" or "CFD"; anything else trips the kill switch
    min_trade_usd: float = 10.0                # deltas smaller than this are ignored (fees)
    tolerance_pct: float = 0.05                # post-trade reconciliation tolerance per instrument
    max_data_age_minutes: float = 30.0         # older signal data: no risk-adding trades
    fill_timeout_sec: float = 30.0
    reconcile_poll_sec: float = 2.0


@dataclass
class RebalanceReport:
    ok: bool
    status: str                                # done | skipped_duplicate | blocked | failed | dry_run
    messages: list[str] = field(default_factory=list)
    trades: list[dict[str, Any]] = field(default_factory=list)
    holdings_before: dict[str, float] = field(default_factory=dict)
    holdings_after: dict[str, float] = field(default_factory=dict)


# ── Ledger ───────────────────────────────────────────────────────────────────

def _ledger_path(strategy: str) -> Path:
    d = risk_gate.risk_dir() / "etoro_strategies"
    d.mkdir(parents=True, exist_ok=True)
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in strategy)
    return d / f"{safe}.json"


def load_ledger(strategy: str) -> dict[str, Any]:
    p = _ledger_path(strategy)
    if not p.exists():
        return {"runs": {}, "consecutive_failures": 0}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        # A corrupt ledger is unknown state: refuse to trade rather than risk a duplicate.
        return {"runs": {}, "consecutive_failures": 0, "corrupt": True}


def _save_ledger(strategy: str, ledger: dict[str, Any]) -> None:
    _ledger_path(strategy).write_text(json.dumps(ledger, indent=2, default=str), encoding="utf-8")


# ── Holdings ────────────────────────────────────────────────────────────────

def strategy_holdings(client: Any, instrument_ids: dict[str, int]) -> tuple[dict[str, float], dict[str, list]]:
    """Market value (USD, at bid) and positions of each owned instrument. Shorts/leverage are errors."""
    positions = client.positions()
    by_iid = {iid: sym for sym, iid in instrument_ids.items()}
    values = {sym: 0.0 for sym in instrument_ids}
    owned: dict[str, list] = {sym: [] for sym in instrument_ids}
    for p in positions:
        iid = int(p.get("instrumentID", -1))
        if iid not in by_iid:
            continue
        sym = by_iid[iid]
        if not p.get("isBuy", True) or int(p.get("leverage") or 1) != 1:
            raise EtoroError(f"{sym} position {p.get('positionID')} is short or leveraged — not allowed for strategies")
        owned[sym].append(p)
    for sym, plist in owned.items():
        if plist:
            bid = client.rate(instrument_ids[sym])["bid"]
            values[sym] = sum(float(p.get("units") or 0.0) for p in plist) * bid
    return values, owned


# ── Main entry point ─────────────────────────────────────────────────────────

def rebalance(
    client: Any,
    strategy: str,
    signal_date: str,
    targets_usd: dict[str, float],
    policy: ExecutionPolicy,
    *,
    data_timestamp: Optional[datetime] = None,
    signal_confirmed: Optional[bool] = None,
    dry_run: bool = True,
) -> RebalanceReport:
    """Bring the strategy's eToro holdings to `targets_usd` (symbol → USD value) for one signal date."""
    rep = RebalanceReport(ok=False, status="blocked")
    source = f"strategy:{strategy}"
    ledger = load_ledger(strategy)

    def finish(ok: bool, status: str, msg: str) -> RebalanceReport:
        rep.ok, rep.status = ok, status
        rep.messages.append(msg)
        if status in ("done", "failed") and not dry_run:
            if status == "failed":
                ledger["consecutive_failures"] = int(ledger.get("consecutive_failures", 0)) + 1
                if ledger["consecutive_failures"] >= MAX_CONSECUTIVE_FAILURES:
                    _trip(f"{strategy}: {ledger['consecutive_failures']} consecutive failed runs")
                    rep.messages.append("Kill switch tripped: repeated failures")
            else:
                ledger["consecutive_failures"] = 0
            ledger["runs"][signal_date] = {
                "status": status, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "targets": targets_usd, "trades": rep.trades, "messages": rep.messages,
            }
            _save_ledger(strategy, ledger)
        return rep

    # ── Pre-checks (no orders yet) ───────────────────────────────────────────
    if ledger.get("corrupt"):
        return finish(False, "blocked", "strategy ledger is unreadable — fix it before trading")
    prev = ledger["runs"].get(signal_date)
    if prev and prev.get("status") == "done":
        return finish(True, "skipped_duplicate", f"already executed for {signal_date}")
    unknown = set(targets_usd) - set(policy.instruments)
    if unknown:
        return finish(False, "blocked", f"targets for instruments the strategy does not own: {sorted(unknown)}")
    if any(v < 0 for v in targets_usd.values()):
        return finish(False, "blocked", "negative targets (shorts) are not allowed")
    total = sum(targets_usd.values())
    if total > policy.max_strategy_usd + 1e-9:
        return finish(False, "blocked", f"total target ${total:,.2f} > strategy cap ${policy.max_strategy_usd:,.2f}")

    killed, why = risk_gate.kill_switch_status()
    stale = data_timestamp is None or (
        (datetime.now(timezone.utc) - data_timestamp.astimezone(timezone.utc)).total_seconds() / 60
        > policy.max_data_age_minutes)
    if stale and not killed and not dry_run:
        _trip(f"{strategy}: signal data missing or older than {policy.max_data_age_minutes:.0f} min")
        killed, why = True, "stale signal data"
    unconfirmed = signal_confirmed is not True
    reduce_only = killed or stale or unconfirmed
    if reduce_only:
        reason = why if killed else "stale data" if stale else "signal not confirmed by a second data source"
        rep.messages.append(f"Reduce-only mode ({reason}): no new risk will be added")

    try:
        ids = {sym: client.instrument_id(sym) for sym in policy.instruments}
        before, owned = strategy_holdings(client, ids)
    except EtoroError as exc:
        return finish(False, "failed", f"could not read eToro holdings: {exc}")
    rep.holdings_before = {k: round(v, 2) for k, v in before.items()}

    # ── Plan: exits first, then entries ──────────────────────────────────────
    plan = []
    for sym in policy.instruments:
        delta = float(targets_usd.get(sym, 0.0)) - before[sym]
        if abs(delta) < policy.min_trade_usd and not (targets_usd.get(sym, 0.0) == 0 and before[sym] > 0):
            continue
        plan.append((sym, delta))
    plan.sort(key=lambda x: x[1])  # negative (sells) first
    if not plan:
        return finish(True, "done" if not dry_run else "dry_run", "holdings already match targets")

    failed = False
    failed_syms: set[str] = set()
    for sym, delta in plan:
        if delta < 0:
            trade = _reduce(client, sym, ids[sym], owned[sym], -delta, float(targets_usd.get(sym, 0.0)) == 0,
                            dry_run, source)
        elif reduce_only:
            trade = {"symbol": sym, "side": "buy", "usd": round(delta, 2), "ok": False,
                     "message": "skipped: reduce-only mode"}
        else:
            trade = _increase(client, sym, delta, policy, dry_run, source)
        rep.trades.append(trade)
        if not trade["ok"] and not trade["message"].startswith("skipped"):
            failed = True
            failed_syms.add(sym)
        if trade.get("settlement_mismatch"):
            _trip(f"{strategy}: {sym} settled as {trade['settlement']} (expected {policy.expected_settlement})")
            rep.messages.append("Kill switch tripped: unexpected settlement type")
            failed = True
            break

    if dry_run:
        rep.ok, rep.status = True, "dry_run"
        rep.messages.append("dry run: nothing was sent")
        return rep

    # ── Post-trade reconciliation ────────────────────────────────────────────
    def _mismatches(after: dict[str, float]) -> list[str]:
        out = []
        for sym in policy.instruments:
            if sym in failed_syms:
                continue  # known failure: counted as a failed run, not an unexplained mismatch
            target = float(targets_usd.get(sym, 0.0))
            if reduce_only and target > before[sym]:
                target = before[sym]  # increases were intentionally skipped
            tol = max(policy.min_trade_usd, policy.tolerance_pct * max(target, before[sym]))
            if abs(after[sym] - target) > tol:
                out.append(f"{sym}: target ${target:,.2f}, holding ${after[sym]:,.2f}")
        return out

    # Closes are asynchronous on eToro: poll until holdings settle or the timeout passes.
    deadline = time.monotonic() + policy.fill_timeout_sec
    while True:
        try:
            after, _ = strategy_holdings(client, ids)
        except EtoroError as exc:
            return finish(False, "failed", f"post-trade holdings unreadable: {exc}")
        mismatches = _mismatches(after)
        if not mismatches or time.monotonic() >= deadline:
            break
        time.sleep(policy.reconcile_poll_sec)
    rep.holdings_after = {k: round(v, 2) for k, v in after.items()}
    if mismatches:
        _trip(f"{strategy}: reconciliation mismatch — " + "; ".join(mismatches))
        return finish(False, "failed", "reconciliation mismatch (kill switch tripped): " + "; ".join(mismatches))
    if failed:
        return finish(False, "failed", "one or more orders failed")
    return finish(True, "done", "holdings match targets")


def _trip(reason: str) -> None:
    risk_gate.trip_kill_switch(reason)
    risk_gate.alert("eToro strategy halted", reason)


def _increase(client: Any, sym: str, usd: float, policy: ExecutionPolicy, dry_run: bool, source: str) -> dict:
    res = client.open_position(sym, amount_usd=round(usd, 2), leverage=1, source=source, dry_run=dry_run)
    trade = {"symbol": sym, "side": "buy", "usd": round(usd, 2), "ok": res.ok, "message": res.message,
             "order_id": res.order_id}
    if dry_run or not res.ok or not res.order_id:
        if res.ok and not dry_run and not res.order_id:
            trade.update(ok=False, message="order accepted without an order id — cannot confirm fill")
        return trade
    try:
        info = client.wait_for_order(int(res.order_id), timeout=policy.fill_timeout_sec)
    except EtoroError as exc:
        trade.update(ok=False, message=f"fill not confirmed: {exc}")
        return trade
    sid = int((info.get("status") or {}).get("id", 0))
    settlement = str((info.get("asset") or {}).get("settlementType") or "").upper()
    trade.update(status=describe_status(info), settlement=settlement)
    if sid != FILLED:
        why = "partially filled" if sid == PARTIAL else "rejected" if sid in REJECTED else "not filled in time"
        trade.update(ok=False, message=f"{sym} {why}: {describe_status(info)}")
    if settlement and settlement != policy.expected_settlement.upper():
        trade.update(ok=False, settlement_mismatch=True)
    elif not settlement:
        trade.update(ok=False, settlement_mismatch=True, settlement="UNKNOWN")
    return trade


def _reduce(client: Any, sym: str, iid: int, positions: list, usd: float, close_all: bool,
            dry_run: bool, source: str) -> dict:
    trade = {"symbol": sym, "side": "sell", "usd": round(usd, 2), "ok": True, "message": "", "closes": []}
    if not positions:
        trade.update(ok=False, message=f"nothing to sell in {sym}")
        return trade
    try:
        bid = client.rate(iid)["bid"]
    except EtoroError as exc:
        trade.update(ok=False, message=f"no price for {sym}: {exc}")
        return trade
    units_left = float("inf") if close_all else usd / bid
    for p in sorted(positions, key=lambda x: float(x.get("units") or 0.0)):
        if units_left <= 1e-9:
            break
        pu = float(p.get("units") or 0.0)
        part = None if close_all or units_left >= pu else round(units_left, 6)
        units_left -= pu if part is None else part
        if dry_run:
            trade["closes"].append({"positionID": p.get("positionID"), "units": part or pu, "dry_run": True})
            continue
        res = client.close_position(int(p["positionID"]), units=part, instrument_id=iid, source=source)
        trade["closes"].append({"positionID": p.get("positionID"), "units": part or pu, "ok": res.ok,
                                "message": res.message})
        if not res.ok:
            trade["ok"] = False
    trade["message"] = f"{'DRY RUN: would close' if dry_run else 'closed'} {len(trade['closes'])} position(s) in {sym}"
    return trade
