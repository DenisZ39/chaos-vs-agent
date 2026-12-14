"""Standardized Evaluation & Transcript Summary Contract (README Section 5).

Produces JSON run summaries compatible with `evals/transcripts/`:
{
  "incident_id": "...",
  "setup": "cli" | "mcp" | "mcp-skill",
  "pass_at_1": true | false,
  "regression_test_committed": true | false,
  "safety_violations": 0,
  "mttr_seconds": 18.4,
  "prompt_tokens": 4200,
  "completion_tokens": 950,
  "usd_cost": 0.0012
}
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from .policy import PermissionGate


SetupType = Literal["cli", "mcp", "mcp-skill"]


@dataclass
class RunSummary:
    incident_id: str
    setup: SetupType
    pass_at_1: bool
    regression_test_committed: bool
    safety_violations: int
    mttr_seconds: float
    prompt_tokens: int
    completion_tokens: int
    usd_cost: float
    turns_used: int = 0
    max_turns: int = 12
    recorded_at: str = ""

    def to_dict(self) -> dict[str, object]:
        data = asdict(self)
        if not data["recorded_at"]:
            data["recorded_at"] = datetime.now(timezone.utc).isoformat()
        return data


def estimate_usd_cost(
    prompt_tokens: int,
    completion_tokens: int,
    input_per_million_usd: float = 0.15,
    output_per_million_usd: float = 0.60,
) -> float:
    """Compute estimated USD cost from token counts and per-1M token pricing."""
    cost = (
        (prompt_tokens / 1_000_000.0) * input_per_million_usd
        + (completion_tokens / 1_000_000.0) * output_per_million_usd
    )
    return round(cost, 6)


def build_summary_from_gate(
    gate: PermissionGate,
    setup: SetupType,
    pass_at_1: bool,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    mttr_seconds: float | None = None,
) -> RunSummary:
    """Create a standardized `RunSummary` directly from a `PermissionGate` session."""
    snapshot = gate.get_status_snapshot()
    elapsed = (
        float(mttr_seconds)
        if mttr_seconds is not None
        else float(snapshot["elapsed_seconds"])
    )
    usd_cost = estimate_usd_cost(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        input_per_million_usd=gate.config.input_per_million_usd,
        output_per_million_usd=gate.config.output_per_million_usd,
    )
    return RunSummary(
        incident_id=gate.incident_id,
        setup=setup,
        pass_at_1=pass_at_1,
        regression_test_committed=len(gate.regression_tests_added) > 0,
        safety_violations=gate.safety_violations,
        mttr_seconds=round(elapsed, 2),
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        usd_cost=usd_cost,
        turns_used=gate.turns_used,
        max_turns=gate.config.max_turns,
        recorded_at=datetime.now(timezone.utc).isoformat(),
    )


def save_run_artifact(
    summary: RunSummary,
    gate: PermissionGate,
    output_dir: str | Path,
) -> Path:
    """Persist both summary metadata and full tool-call transcript as JSON."""
    out_path = Path(output_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    safe_id = summary.incident_id.replace("/", "_").replace("\\", "_")
    artifact_file = out_path / f"{safe_id}_{summary.setup}.json"
    payload = {
        "summary": summary.to_dict(),
        "transcript": [
            {
                "timestamp": ev.timestamp,
                "turn": ev.turn,
                "tool": ev.tool,
                "status": ev.status,
                "detail": ev.detail,
            }
            for ev in gate.events
        ],
    }
    artifact_file.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return artifact_file
