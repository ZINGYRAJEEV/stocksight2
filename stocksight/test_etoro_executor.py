"""Tests for the eToro strategy executor (simulated broker, no network)."""

from __future__ import annotations

import os
import unittest
from datetime import datetime, timedelta, timezone
from tempfile import TemporaryDirectory
from unittest.mock import patch

import risk_gate
from etoro_client import OrderResult
from etoro_executor import ExecutionPolicy, load_ledger, rebalance
from position_trading_execution import ExecutionConfig, validate_execution_config

IDS = {"QQQ": 3006, "QLD": 15727, "TQQQ": 4465, "AAPL": 1001}
PRICE = {3006: 500.0, 15727: 100.0, 4465: 50.0, 1001: 200.0}


class SimBroker:
    """Holds positions; opens fill immediately with a chosen status/settlement; closes remove units."""

    def __init__(self, status=3, settlement="REAL", positions=None, close_ok=True, close_silently_ignored=False):
        self.status, self.settlement, self.close_ok = status, settlement, close_ok
        self.close_silently_ignored = close_silently_ignored
        self.pos = positions or []
        self.opens, self.closes, self._next = [], [], 100

    def instrument_id(self, sym):
        return IDS[sym]

    def rate(self, iid):
        return {"bid": PRICE[iid], "ask": PRICE[iid]}

    def positions(self):
        return [dict(p) for p in self.pos]

    def open_position(self, sym, *, amount_usd, leverage, source, dry_run):
        self.opens.append((sym, amount_usd, leverage, dry_run))
        if dry_run:
            return OrderResult(True, "DRY RUN", symbol=sym)
        self._next += 1
        if self.status == 3:
            self.pos.append({"positionID": self._next, "instrumentID": IDS[sym], "isBuy": True, "leverage": 1,
                             "units": amount_usd / PRICE[IDS[sym]], "amount": amount_usd})
        return OrderResult(True, "accepted", symbol=sym, order_id=self._next)

    def wait_for_order(self, order_id, timeout=30):
        return {"status": {"id": self.status, "name": "x"}, "asset": {"settlementType": self.settlement}}

    def close_position(self, position_id, *, units=None, instrument_id=None, source=""):
        self.closes.append((position_id, units))
        if not self.close_ok:
            return OrderResult(False, "close failed")
        if self.close_silently_ignored:
            return OrderResult(True, "closed")  # broker says yes, position stays
        for p in list(self.pos):
            if p["positionID"] == position_id:
                if units is None or units >= p["units"] - 1e-9:
                    self.pos.remove(p)
                else:
                    p["units"] -= units
        return OrderResult(True, "closed")


def _pos(pid, sym, usd, **kw):
    return {"positionID": pid, "instrumentID": IDS[sym], "isBuy": True, "leverage": 1,
            "units": usd / PRICE[IDS[sym]], "amount": usd, **kw}


POLICY = ExecutionPolicy(max_strategy_usd=300, instruments=("QQQ", "QLD", "TQQQ"), fill_timeout_sec=0,
                         reconcile_poll_sec=0)
NOW = datetime.now(timezone.utc)


class _Case(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self._env = patch.dict(os.environ, {"STOCKSIGHT_RISK_DIR": self._tmp.name}, clear=False)
        self._env.start()
        os.environ.pop("STOCKSIGHT_KILL_SWITCH", None)

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()

    def run_(self, broker, targets, date="2026-12-18", **kw):
        kw.setdefault("data_timestamp", NOW)
        kw.setdefault("signal_confirmed", True)
        kw.setdefault("dry_run", False)
        return rebalance(broker, "ndx_v3", date, targets, POLICY, **kw)


class TestRebalance(_Case):
    def test_buys_to_target_and_records_ledger(self):
        b = SimBroker()
        rep = self.run_(b, {"QLD": 200})
        self.assertTrue(rep.ok, rep.messages)
        self.assertEqual(rep.status, "done")
        self.assertEqual(b.opens, [("QLD", 200.0, 1, False)])
        self.assertEqual(load_ledger("ndx_v3")["runs"]["2026-12-18"]["status"], "done")

    def test_same_signal_date_runs_once(self):
        b = SimBroker()
        self.run_(b, {"QLD": 200})
        rep = self.run_(b, {"QLD": 200})
        self.assertEqual(rep.status, "skipped_duplicate")
        self.assertEqual(len(b.opens), 1)

    def test_rerun_after_crash_only_trades_the_difference(self):
        b = SimBroker(positions=[_pos(1, "QLD", 150)])  # half bought before a crash
        rep = self.run_(b, {"QLD": 200})
        self.assertTrue(rep.ok, rep.messages)
        self.assertEqual(b.opens, [("QLD", 50.0, 1, False)])

    def test_switch_sells_first_then_buys(self):
        b = SimBroker(positions=[_pos(1, "QLD", 200)])
        rep = self.run_(b, {"TQQQ": 200})
        self.assertTrue(rep.ok, rep.messages)
        self.assertEqual([t["side"] for t in rep.trades], ["sell", "buy"])
        self.assertEqual(b.closes, [(1, None)])

    def test_partial_reduce_closes_units(self):
        b = SimBroker(positions=[_pos(1, "QQQ", 300)])
        rep = self.run_(b, {"QQQ": 100})
        self.assertTrue(rep.ok, rep.messages)
        self.assertAlmostEqual(b.closes[0][1], 200 / 500.0)

    def test_strategy_cap(self):
        rep = self.run_(SimBroker(), {"TQQQ": 301})
        self.assertEqual(rep.status, "blocked")
        self.assertIn("strategy cap", rep.messages[-1])

    def test_foreign_instrument_and_shorts_blocked(self):
        self.assertEqual(self.run_(SimBroker(), {"AAPL": 50}).status, "blocked")
        self.assertEqual(self.run_(SimBroker(), {"QQQ": -50}).status, "blocked")

    def test_leveraged_or_short_holding_refused(self):
        b = SimBroker(positions=[_pos(1, "QQQ", 100, leverage=2)])
        rep = self.run_(b, {"QQQ": 100})
        self.assertFalse(rep.ok)
        self.assertIn("short or leveraged", rep.messages[-1])

    def test_unrelated_positions_ignored(self):
        b = SimBroker(positions=[_pos(9, "AAPL", 1000)])
        self.assertTrue(self.run_(b, {"QQQ": 100}).ok)
        self.assertEqual(b.closes, [])

    def test_dry_run_sends_nothing_and_no_ledger(self):
        b = SimBroker(positions=[_pos(1, "QLD", 200)])
        rep = self.run_(b, {"TQQQ": 200}, dry_run=True)
        self.assertEqual(rep.status, "dry_run")
        self.assertEqual(b.closes, [])
        self.assertTrue(all(o[3] for o in b.opens))
        self.assertNotIn("2026-12-18", load_ledger("ndx_v3")["runs"])


class TestSafety(_Case):
    def test_cfd_settlement_trips_kill_switch(self):
        rep = self.run_(SimBroker(settlement="CFD"), {"TQQQ": 100})
        self.assertFalse(rep.ok)
        self.assertTrue(risk_gate.kill_switch_status()[0])

    def test_rejected_fill_is_failure(self):
        rep = self.run_(SimBroker(status=4), {"QQQ": 100})
        self.assertFalse(rep.ok)
        self.assertEqual(rep.status, "failed")

    def test_two_failed_runs_trip_kill_switch(self):
        b = SimBroker(status=4)
        self.run_(b, {"QQQ": 100}, date="2026-12-17")
        self.assertFalse(risk_gate.kill_switch_status()[0])
        self.run_(b, {"QQQ": 100}, date="2026-12-18")
        self.assertTrue(risk_gate.kill_switch_status()[0])

    def test_unexplained_mismatch_trips(self):
        b = SimBroker(positions=[_pos(1, "QQQ", 300)], close_silently_ignored=True)
        rep = self.run_(b, {"QQQ": 0})
        self.assertFalse(rep.ok)
        self.assertIn("reconciliation", rep.messages[-1])
        self.assertTrue(risk_gate.kill_switch_status()[0])

    def test_known_close_failure_counts_but_does_not_trip_alone(self):
        rep = self.run_(SimBroker(positions=[_pos(1, "QQQ", 300)], close_ok=False), {"QQQ": 0})
        self.assertEqual(rep.status, "failed")
        self.assertFalse(risk_gate.kill_switch_status()[0])

    def test_kill_switch_allows_sells_only(self):
        risk_gate.trip_kill_switch("test")
        b = SimBroker(positions=[_pos(1, "QLD", 200)])
        rep = self.run_(b, {"TQQQ": 200})
        self.assertEqual(b.closes, [(1, None)])
        self.assertEqual(b.opens, [])
        self.assertTrue(rep.ok, rep.messages)

    def test_stale_data_trips_and_reduces_only(self):
        b = SimBroker()
        rep = self.run_(b, {"QQQ": 100}, data_timestamp=NOW - timedelta(hours=2))
        self.assertEqual(b.opens, [])
        self.assertTrue(risk_gate.kill_switch_status()[0])
        self.assertTrue(any("Reduce-only" in m for m in rep.messages))

    def test_missing_data_timestamp_is_stale(self):
        b = SimBroker()
        self.run_(b, {"QQQ": 100}, data_timestamp=None)
        self.assertEqual(b.opens, [])

    def test_corrupt_ledger_blocks(self):
        from etoro_executor import _ledger_path
        _ledger_path("ndx_v3").write_text("{not json", encoding="utf-8")
        self.assertEqual(self.run_(SimBroker(), {"QQQ": 100}).status, "blocked")


class TestSignalConfirmation(_Case):
    def test_unconfirmed_signal_is_reduce_only_without_trip(self):
        for flag in (False, None):
            b = SimBroker(positions=[_pos(1, "QLD", 200)])
            rep = self.run_(b, {"TQQQ": 200}, signal_confirmed=flag, date=f"d-{flag}")
            self.assertEqual(b.opens, [])
            self.assertEqual(b.closes, [(1, None)])  # exits still run
            self.assertTrue(any("second data source" in m for m in rep.messages))
        self.assertFalse(risk_gate.kill_switch_status()[0])


class TestUnifiedKillSwitch(_Case):
    def test_position_live_mode_respects_central_kill_switch(self):
        cfg = ExecutionConfig(mode="live", live_confirm="YES", kill_switch=False)
        self.assertTrue(validate_execution_config(cfg)[0])
        risk_gate.trip_kill_switch("test")
        ok, why = validate_execution_config(cfg)
        self.assertFalse(ok)
        self.assertIn("Central", why)


if __name__ == "__main__":
    unittest.main()
