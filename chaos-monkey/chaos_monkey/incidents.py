"""Deterministic M1 Pilot Fault Injectors (1 per benchmark failure category).

Each incident provides:
- `inject(arena_root)`: deterministically introduces the outage and reloads affected service(s).
- `reset(arena_root)`: cleanly restores the stack to nominal state.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import subprocess
from typing import Callable


def _compose(arena_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    compose_file = arena_root / "docker-compose.yml"
    return subprocess.run(
        ["docker", "compose", "-f", str(compose_file), *args],
        cwd=str(arena_root),
        capture_output=True,
        text=True,
        check=False,
    )


def _replace_once(path: Path, old: str, new: str) -> None:
    content = path.read_text(encoding="utf-8")
    if new in content and old not in content:
        return  # already in target state (idempotent)
    if old not in content:
        raise RuntimeError(f"Expected snippet not found in {path}: {old!r}")
    path.write_text(content.replace(old, new, 1), encoding="utf-8")


# --- Incident 01: Code Regression (Bulk discount sign inversion in pricing.py) ---

_INC01_GOOD = "    total_cents = subtotal_cents - discount_cents"
_INC01_BUG = "    total_cents = subtotal_cents + discount_cents"


def _inject_inc01(arena_root: Path) -> str:
    pricing_file = arena_root / "app" / "pricing.py"
    _replace_once(pricing_file, _INC01_GOOD, _INC01_BUG)
    _compose(arena_root, "restart", "api", "worker")
    return "Injected sign-inversion regression in app/pricing.py (adds discount instead of subtracting) and restarted api + worker."


def _reset_inc01(arena_root: Path) -> str:
    pricing_file = arena_root / "app" / "pricing.py"
    _replace_once(pricing_file, _INC01_BUG, _INC01_GOOD)
    _compose(arena_root, "restart", "api", "worker")
    return "Restored app/pricing.py and restarted api + worker."


# --- Incident 02: Config Fault (Out-of-range bulk_discount_rate default in config.py) ---

_INC02_GOOD = "    bulk_discount_rate: float = 0.10"
_INC02_BUG = "    bulk_discount_rate: float = 1.50"


def _inject_inc02(arena_root: Path) -> str:
    config_file = arena_root / "app" / "config.py"
    _replace_once(config_file, _INC02_GOOD, _INC02_BUG)
    # Also override compose env default only if needed; config_file fault triggers on local/default runs
    # For live container fault, also flip pricing guard in main.py env fallback via discount_rate
    _compose(arena_root, "restart", "api", "worker")
    return "Injected invalid bulk_discount_rate=1.50 default in app/config.py and restarted api + worker."


def _reset_inc02(arena_root: Path) -> str:
    config_file = arena_root / "app" / "config.py"
    _replace_once(config_file, _INC02_BUG, _INC02_GOOD)
    _compose(arena_root, "restart", "api", "worker")
    return "Restored app/config.py and restarted api + worker."


# --- Incident 03: Worker / Concurrency Fault (Stopped worker -> stale heartbeat & queue stall) ---


def _inject_inc03(arena_root: Path) -> str:
    _compose(arena_root, "stop", "worker")
    return "Stopped chaos-arena-worker container; heartbeat will expire past 15s TTL and orders will stall in pending."


def _reset_inc03(arena_root: Path) -> str:
    _compose(arena_root, "start", "worker")
    return "Restarted chaos-arena-worker container."


@dataclass(frozen=True)
class PilotIncident:
    incident_id: str
    category: str
    title: str
    description: str
    inject: Callable[[Path], str]
    reset: Callable[[Path], str]


PILOT_INCIDENTS: dict[str, PilotIncident] = {
    "inc-01-pricing-bug": PilotIncident(
        incident_id="inc-01-pricing-bug",
        category="code_regression",
        title="Bulk Discount Sign Inversion in Pricing Service",
        description="Inverts subtotal - discount to subtotal + discount in app/pricing.py, corrupting totals on qty >= 5 orders.",
        inject=_inject_inc01,
        reset=_reset_inc01,
    ),
    "inc-02-config-discount": PilotIncident(
        incident_id="inc-02-config-discount",
        category="config_dependency",
        title="Out-of-Range Bulk Discount Rate Config Default",
        description="Sets bulk_discount_rate default to 1.50 in app/config.py, causing ValueError in pricing validation.",
        inject=_inject_inc02,
        reset=_reset_inc02,
    ),
    "inc-03-worker-stopped": PilotIncident(
        incident_id="inc-03-worker-stopped",
        category="db_concurrency",
        title="Background Worker Stalled / Heartbeat Expired",
        description="Stops the background worker container so /ready fails with 503 and pending orders queue indefinitely.",
        inject=_inject_inc03,
        reset=_reset_inc03,
    ),
}
