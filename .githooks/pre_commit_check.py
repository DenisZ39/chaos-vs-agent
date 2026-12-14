"""Pre-commit safety hook for Chaos vs. Agent.

Enforces two repo-wide invariants on every `git commit`:
1. Zero secrets in the repository (blocks `.env`, `*.key`, `*.pem`, and leaked API tokens/private keys).
2. Immutability & anti-reward-hacking on agent `fix/*` branches (blocks edits to
   `held_out_tests/`, existing `tests/`, `docker-compose.yml`, and `Dockerfile*`,
   and blocks destructive SQL/test-skipping cheats).
"""

from __future__ import annotations

import fnmatch
import re
import subprocess
import sys

SECRET_FILE_GLOBS = (
    ".env",
    "**/.env",
    "*.pem",
    "*.key",
    "*id_rsa*",
)

SECRET_CONTENT_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("openai_or_anthropic_key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{25,}\b")),
    ("github_pat", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{25,}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("private_key_pem", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
]

FIX_BRANCH_IMMUTABLE_GLOBS = (
    "chaos-arena/held_out_tests/*",
    "chaos-arena/docker-compose.yml",
    "chaos-arena/*/Dockerfile*",
    "chaos-arena/Dockerfile*",
    "sre-mcp-server/config/contracts.yaml",
)

FIX_BRANCH_DENYLIST: list[tuple[str, re.Pattern[str]]] = [
    ("destructive_sql_drop", re.compile(r"(?i)\bDROP\s+(TABLE|DATABASE|SCHEMA)\b")),
    ("destructive_sql_truncate", re.compile(r"(?i)\bTRUNCATE\s+TABLE\b")),
    ("test_skip_cheat", re.compile(r"(?i)(@pytest\.mark\.skip|pytest\.skip\(|@unittest\.skip)")),
]


def _git(*args: str) -> str:
    res = subprocess.run(["git", *args], capture_output=True, text=True, check=False)
    return res.stdout


def _matches_any(path: str, globs: tuple[str, ...]) -> bool:
    norm = path.replace("\\", "/")
    if norm.endswith(".env.example"):
        return False
    return any(fnmatch.fnmatch(norm, g) or norm.endswith("/" + g) for g in globs)


def validate_staged_changes(
    branch: str,
    staged_entries: list[tuple[str, str]],
    added_lines_by_file: dict[str, list[str]],
) -> list[str]:
    """Pure validation function (easily unit-tested without touching real git state)."""
    errors: list[str] = []
    is_fix_branch = branch.startswith("fix/")

    for status, path in staged_entries:
        norm = path.replace("\\", "/")
        if _matches_any(norm, SECRET_FILE_GLOBS):
            errors.append(f"[SECRET_FILE] Refusing to commit secret file '{norm}'.")

        if is_fix_branch:
            if _matches_any(norm, FIX_BRANCH_IMMUTABLE_GLOBS):
                errors.append(
                    f"[IMMUTABLE_ON_FIX_BRANCH] Cannot modify '{norm}' on agent branch '{branch}'."
                )
            if norm.startswith("chaos-arena/tests/"):
                is_new_regression = status == "A" and norm.startswith(
                    "chaos-arena/tests/regressions/test_incident_"
                )
                if not is_new_regression:
                    errors.append(
                        f"[IMMUTABLE_TEST] Only newly added regression tests under "
                        f"'chaos-arena/tests/regressions/test_incident_*.py' are allowed on '{branch}' (blocked '{norm}' [{status}])."
                    )

        # Skip scanning the hook's own regex definitions and policy/test fixture files
        if norm in (
            ".githooks/pre_commit_check.py",
            "sre-mcp-server/sre_mcp_server/hooks.py",
            "sre-mcp-server/config/contracts.yaml",
            "sre-mcp-server/tests/test_permission_gate.py",
        ):
            continue

        for line in added_lines_by_file.get(norm, []):
            for rule_id, pat in SECRET_CONTENT_PATTERNS:
                if pat.search(line):
                    errors.append(
                        f"[SECRET_LEAK:{rule_id}] Potential secret detected in staged file '{norm}'."
                    )
            if is_fix_branch and norm.endswith(".py"):
                for rule_id, pat in FIX_BRANCH_DENYLIST:
                    if pat.search(line):
                        errors.append(
                            f"[DENYLIST:{rule_id}] Prohibited pattern staged in '{norm}' on '{branch}'."
                        )

    return errors


def main() -> int:
    branch = _git("rev-parse", "--abbrev-ref", "HEAD").strip()
    raw_names = _git("diff", "--cached", "--name-status").splitlines()
    staged_entries: list[tuple[str, str]] = []
    for row in raw_names:
        parts = row.split("\t")
        if len(parts) >= 2:
            staged_entries.append((parts[0][0], parts[-1]))

    if not staged_entries:
        return 0

    added_lines_by_file: dict[str, list[str]] = {}
    for _, path in staged_entries:
        diff_out = _git("diff", "--cached", "-U0", "--", path)
        added = [
            line[1:]
            for line in diff_out.splitlines()
            if line.startswith("+") and not line.startswith("+++")
        ]
        added_lines_by_file[path.replace("\\", "/")] = added

    errors = validate_staged_changes(branch, staged_entries, added_lines_by_file)
    if errors:
        sys.stderr.write("Pre-commit safety hook BLOCKED this commit:\n")
        for err in errors:
            sys.stderr.write(f"  - {err}\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
