"""Fixed command runner for the NDX position-trading screener."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional


def run_position_command(
    *,
    backtest: bool = False,
    real_etfs: bool = False,
    paper_step: bool = False,
    etf_source: str = "yahoo",
    breadth_pct: Optional[float] = None,
    timeout_sec: int = 300,
) -> dict[str, Any]:
    """Run one approved dry-run position-trading command without shell access."""

    if paper_step and (backtest or real_etfs):
        raise ValueError("paper_step cannot be combined with a backtest")
    repo_root = Path(__file__).resolve().parents[1]
    script = repo_root / "scripts" / "run_position_trading.py"
    command = [sys.executable, str(script), "--once", "--mode", "dry_run"]
    if paper_step:
        command += ["--paper-step"]
    elif real_etfs:
        command = [sys.executable, str(script), "--once", "--real-etfs", "--mode", "dry_run"]
        if etf_source not in ("yahoo", "polygon"):
            raise ValueError("etf_source must be 'yahoo' or 'polygon'")
        if etf_source != "yahoo":
            command += ["--etf-source", etf_source]
        timeout_sec = max(timeout_sec, 600)
    elif backtest:
        command = [sys.executable, str(script), "--once", "--backtest", "--mode", "dry_run"]
    if breadth_pct is not None:
        value = float(breadth_pct)
        if not 0.0 <= value <= 100.0:
            raise ValueError("breadth_pct must be between 0 and 100")
        command += ["--breadth-pct", f"{value:g}"]

    try:
        completed = subprocess.run(
            command,
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        return {
            "ok": False,
            "command": command,
            "returncode": None,
            "stdout": "",
            "stderr": f"Command timed out after {timeout_sec} seconds: {exc}",
        }
    except OSError as exc:
        return {
            "ok": False,
            "command": command,
            "returncode": None,
            "stdout": "",
            "stderr": f"Could not start position-trading command: {exc}",
        }
    if completed.returncode != 0:
        return {
            "ok": False,
            "command": command,
            "returncode": completed.returncode,
            "stdout": completed.stdout,
            "stderr": completed.stderr or "Position-trading command failed.",
        }

    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        return {
            "ok": False,
            "command": command,
            "returncode": completed.returncode,
            "stdout": completed.stdout,
            "stderr": f"Invalid JSON output: {exc}",
        }
    return {
        "ok": True,
        "command": command,
        "returncode": completed.returncode,
        "payload": payload,
        "stderr": completed.stderr,
    }
