# `sre-mcp-server` — Scoped MCP Server & Permission Gate (M1)

Owner: **Denis Zamosteanu**

## Quickstart

From the repository root (`chaos-vs-agent/`):

```bash
# 1. Install in editable mode (makes `python -m sre_mcp_server` work globally)
pip install -e ./sre-mcp-server

# 2. Run instant self-check (verifies contracts.yaml, denylist rules, and all 10 MCP tools)
python -m sre_mcp_server --self-check

# 3. Run the automated Permission Gate & MCP integration test suite
python -m unittest discover -s sre-mcp-server/tests -v

# 4. Run the M1 live interactive Permission Gate demo (safe disposable sandbox)
python sre-mcp-server/scripts/demo_permission_gate.py

# 5. Launch MCP server over stdio (used by Setup B agent config)
python -m sre_mcp_server --incident-id inc-01 --max-turns 12 --audit-log evals/transcripts/inc-01_audit.jsonl
```

*(If you haven't run `pip install -e ./sre-mcp-server` yet, prefix commands with `PYTHONPATH=sre-mcp-server`.)*

## Files Overview

- [`PERMISSION_PLAN.md`](PERMISSION_PLAN.md) — Full M1 spec: Definition of Done, Threat Model, Tool Matrix, Immutability & Cost Guardrails.
- [`config/contracts.yaml`](config/contracts.yaml) — Shared Interface Contracts (service names, health URLs, immutable globs, denylist rules, turn/token ceilings). **Andrei can update target URLs/service names here without editing Python code.**
- [`config/agent_setup_a_cli.yaml`](config/agent_setup_a_cli.yaml) — Setup A (Plain CLI baseline) config.
- [`config/agent_setup_b_mcp.yaml`](config/agent_setup_b_mcp.yaml) — Setup B (Scoped MCP Agent) config.
- [`sre_mcp_server/policy.py`](sre_mcp_server/policy.py) — `PermissionGate`, path confinement, immutability checks, denylist scanner, turn ceiling, output truncation, JSONL audit logger.
- [`sre_mcp_server/tools_observability.py`](sre_mcp_server/tools_observability.py) — Read-only tools (`check_service_health`, `get_container_logs`, `get_git_history`, `read_target_file`).
- [`sre_mcp_server/tools_remediation.py`](sre_mcp_server/tools_remediation.py) — Permission-gated remediation tools (`create_fix_branch`, `apply_code_patch`, `add_regression_test`, `run_sandbox_tests`, `reload_service`).
- [`sre_mcp_server/server.py`](sre_mcp_server/server.py) — `FastMCP` server wiring all 10 tools.
- [`sre_mcp_server/transcript_logger.py`](sre_mcp_server/transcript_logger.py) — Standardized `evals/transcripts/` JSON summary builder matching README Section 5.
- [`tests/test_permission_gate.py`](tests/test_permission_gate.py) — Automated security & MCP verification test suite.
