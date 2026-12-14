"""CLI entry point for `python -m sre_mcp_server`."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys

from .server import create_server


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="sre_mcp_server",
        description="Chaos vs. Agent — Scoped SRE MCP Server (M1)",
    )
    parser.add_argument(
        "--contracts",
        default=None,
        help="Path to contracts.yaml (defaults to sre-mcp-server/config/contracts.yaml).",
    )
    parser.add_argument(
        "--target-root",
        default=None,
        help="Override target chaos-arena repository root path.",
    )
    parser.add_argument(
        "--incident-id",
        default="manual-session",
        help="Incident identifier tagged on every audit event.",
    )
    parser.add_argument(
        "--max-turns",
        type=int,
        default=None,
        help="Override maximum allowed tool turns (default: 12).",
    )
    parser.add_argument(
        "--token-budget",
        type=int,
        default=None,
        help="Override token-budget ceiling (default: 80000).",
    )
    parser.add_argument(
        "--audit-log",
        default=None,
        help="Optional JSONL file path where every tool call & block is appended.",
    )
    parser.add_argument(
        "--transport",
        choices=["stdio", "sse", "streamable-http"],
        default="stdio",
        help="MCP transport mode (default: stdio).",
    )
    parser.add_argument(
        "--self-check",
        action="store_true",
        help="Verify contracts loading, registered MCP tools, and policy configuration, then exit.",
    )
    return parser.parse_args(argv)


async def _list_tools_summary(mcp_server: object) -> list[dict[str, str]]:
    tools = await mcp_server.list_tools()  # type: ignore[attr-defined]
    return [
        {"name": t.name, "description": (t.description or "").strip()}
        for t in tools
    ]


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    mcp, gate = create_server(
        contracts_path=args.contracts,
        target_root=args.target_root,
        incident_id=args.incident_id,
        max_turns=args.max_turns,
        token_budget=args.token_budget,
        audit_log_path=args.audit_log,
    )

    if args.self_check:
        tools = asyncio.run(_list_tools_summary(mcp))
        report = {
            "status": "healthy",
            "server": "sre-mcp-server",
            "contracts_path": str(gate.config.config_path),
            "target_root": str(gate.config.target_root),
            "target_exists": gate.config.target_root.exists(),
            "allowed_services": gate.config.allowed_services,
            "reloadable_services": gate.config.reloadable_services,
            "max_turns": gate.config.max_turns,
            "token_budget_ceiling": gate.config.max_total_tokens,
            "denylist_rule_count": len(gate.config.denylist_rules),
            "registered_tool_count": len(tools),
            "registered_tools": tools,
        }
        print(json.dumps(report, indent=2))
        return 0

    mcp.run(transport=args.transport)
    return 0


if __name__ == "__main__":
    sys.exit(main())
