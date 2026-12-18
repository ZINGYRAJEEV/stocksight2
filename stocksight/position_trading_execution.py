"""
Paper/dry-run execution and reconciliation for NDX / TQQQ / SQQQ.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Optional

from position_trading_strategy import PositionAllocation, calculate_share_deltas

try:
    import risk_gate
except ImportError:  # package import
    from . import risk_gate  # type: ignore[no-redef]


@dataclass
class ExecutionConfig:
    mode: str = "dry_run"  # dry_run | paper | live
    live_confirm: str = ""
    kill_switch: bool = True
    max_retries: int = 3
    retry_timeout_sec: int = 600


def reconcile_allocation(
    account_value: float,
    prices: dict[str, float],
    allocation: PositionAllocation,
    current_shares: dict[str, int],
) -> list:
    weights = {
        "TQQQ": allocation.tqqq_target,
        "SQQQ": allocation.sqqq_target,
        "CASH": allocation.cash_target,
    }
    return calculate_share_deltas(account_value, prices, weights, current_shares)


def validate_execution_config(cfg: ExecutionConfig) -> tuple[bool, str]:
    if cfg.mode in ("dry_run", "paper"):
        return True, "No live orders are allowed"
    if cfg.live_confirm != "YES":
        return False, "Live confirmation missing"
    if cfg.kill_switch:
        return False, "Kill switch is ON"
    killed, why = risk_gate.kill_switch_status()  # one switch for every live order path
    if killed:
        return False, f"Central risk-gate kill switch is ON: {why}"
    if cfg.max_retries < 1 or cfg.max_retries > 10:
        return False, "Retry count must be between 1 and 10"
    if cfg.retry_timeout_sec < 30 or cfg.retry_timeout_sec > 3600:
        return False, "Retry timeout must be between 30 and 3600 seconds"
    return True, "Live execution prerequisites satisfied"
