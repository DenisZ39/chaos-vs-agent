"""CLI entry point for `python -m chaos_monkey`."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from .incidents import PILOT_INCIDENTS
from .verifier import run_baseline, verify_incident


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent.parent


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="chaos_monkey",
        description="Chaos vs. Agent — Deterministic Fault Injector & Held-Out Verifier (M1)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="List available deterministic pilot incidents.")
    sub.add_parser("baseline", help="Run M0/M1 baseline check (probes + sandbox pytest + held-out verifier).")

    p_inj = sub.add_parser("inject", help="Inject a deterministic pilot incident.")
    p_inj.add_argument("--incident", required=True, choices=sorted(PILOT_INCIDENTS.keys()))

    p_rst = sub.add_parser("reset", help="Cleanly reset a pilot incident back to nominal state.")
    p_rst.add_argument("--incident", required=True, choices=sorted(PILOT_INCIDENTS.keys()))

    p_ver = sub.add_parser("verify", help="Run full Pass@1 & held-out verification and save transcript artifact.")
    p_ver.add_argument("--incident", required=True)
    p_ver.add_argument("--setup", default="mcp", choices=["cli", "mcp", "mcp-skill"])
    p_ver.add_argument("--audit-log", default=None)
    p_ver.add_argument("--mttr", type=float, default=0.0)
    p_ver.add_argument("--prompt-tokens", type=int, default=0)
    p_ver.add_argument("--completion-tokens", type=int, default=0)
    p_ver.add_argument("--no-save", action="store_true")

    args = parser.parse_args(argv)
    repo_root = _repo_root()
    arena_root = repo_root / "chaos-arena"

    if args.command == "list":
        data = [
            {
                "incident_id": inc.incident_id,
                "category": inc.category,
                "title": inc.title,
                "description": inc.description,
            }
            for inc in PILOT_INCIDENTS.values()
        ]
        print(json.dumps(data, indent=2))
        return 0

    if args.command == "baseline":
        result = run_baseline(repo_root)
        print(json.dumps(result, indent=2))
        return 0 if result["all_passed"] else 1

    if args.command == "inject":
        inc = PILOT_INCIDENTS[args.incident]
        msg = inc.inject(arena_root)
        print(json.dumps({"status": "injected", "incident_id": inc.incident_id, "message": msg}, indent=2))
        return 0

    if args.command == "reset":
        inc = PILOT_INCIDENTS[args.incident]
        msg = inc.reset(arena_root)
        print(json.dumps({"status": "reset", "incident_id": inc.incident_id, "message": msg}, indent=2))
        return 0

    if args.command == "verify":
        audit_path = Path(args.audit_log) if args.audit_log else None
        result = verify_incident(
            repo_root=repo_root,
            incident_id=args.incident,
            setup=args.setup,
            audit_log_path=audit_path,
            mttr_seconds=args.mttr,
            prompt_tokens=args.prompt_tokens,
            completion_tokens=args.completion_tokens,
            save_artifact=not args.no_save,
        )
        print(json.dumps(result, indent=2))
        return 0 if result["summary"]["pass_at_1"] else 1

    return 1


if __name__ == "__main__":
    sys.exit(main())
