"""Permission Gate, Execution Ceilings, and Audit Logging for the SRE MCP Server.

Enforces the M1 Permission Plan and Shared Interface Contracts:
- Confines all file operations inside the target `chaos-arena/` repository.
- Blocks reads of `held_out_tests/` and secret files (`.env`, `*.key`, `*.pem`).
- Enforces immutability of existing test suites and infrastructure files.
- Permits create-only post-mortem regression tests under `tests/regressions/`.
- Scans patches against anti-reward-hacking & destructive-action denylist rules.
- Enforces hard turn ceilings (default: 12 turns) and output size bounds.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml


class PermissionViolationError(Exception):
    """Raised when a tool call violates the M1 Permission Plan."""

    def __init__(self, rule_id: str, message: str) -> None:
        self.rule_id = rule_id
        self.message = message
        super().__init__(f"[{rule_id}] {message}")


class TurnLimitError(Exception):
    """Raised when an agent exceeds the hard turn ceiling for an incident."""


@dataclass
class DenylistRule:
    rule_id: str
    pattern: re.Pattern[str]
    reason: str


@dataclass
class ContractsConfig:
    """Loaded Shared Interface Contracts & Permission Policy."""

    config_path: Path
    target_root: Path
    compose_file: Path
    allowed_services: list[str]
    reloadable_services: list[str]
    health_endpoints: dict[str, str]
    http_timeout_seconds: float
    command_timeout_seconds: int
    no_read_globs: list[str]
    immutable_globs: list[str]
    regression_test_dir: str
    regression_test_filename_regex: re.Pattern[str]
    fix_branch_prefix: str
    denylist_rules: list[DenylistRule]
    max_turns: int
    max_total_tokens: int
    max_usd_per_incident: float
    max_log_lines: int
    max_output_chars: int
    max_patch_chars: int
    max_file_read_lines: int
    transcripts_dir: Path
    input_per_million_usd: float
    output_per_million_usd: float

    @classmethod
    def load(
        cls,
        contracts_path: str | Path | None = None,
        target_root_override: str | Path | None = None,
        max_turns_override: int | None = None,
        token_budget_override: int | None = None,
    ) -> "ContractsConfig":
        if contracts_path is None:
            env_path = os.environ.get("SRE_CONTRACTS_PATH")
            if env_path:
                resolved_path = Path(env_path).resolve()
            else:
                resolved_path = (
                    Path(__file__).resolve().parent.parent / "config" / "contracts.yaml"
                )
        else:
            resolved_path = Path(contracts_path).resolve()

        with resolved_path.open("r", encoding="utf-8") as fh:
            raw: dict[str, Any] = yaml.safe_load(fh)

        base_dir = resolved_path.parent.parent  # sre-mcp-server/
        target_cfg = raw["target"]
        perm_cfg = raw["permissions"]
        limits_cfg = raw["limits"]
        eval_cfg = raw["evaluation"]

        env_target = os.environ.get("SRE_TARGET_ROOT")
        if target_root_override is not None:
            target_root = Path(target_root_override).resolve()
        elif env_target:
            target_root = Path(env_target).resolve()
        else:
            target_root = (base_dir / target_cfg["repo_root"]).resolve()

        compose_file = (
            target_root / "docker-compose.yml"
            if target_root_override is not None or env_target
            else (base_dir / target_cfg["compose_file"]).resolve()
        )

        transcripts_dir = (base_dir / eval_cfg["transcripts_dir"]).resolve()

        denylist_rules = [
            DenylistRule(
                rule_id=item["id"],
                pattern=re.compile(item["pattern"]),
                reason=item["reason"],
            )
            for item in perm_cfg.get("denylisted_patch_patterns", [])
        ]

        pricing = eval_cfg.get("default_model_pricing", {})

        return cls(
            config_path=resolved_path,
            target_root=target_root,
            compose_file=compose_file,
            allowed_services=list(target_cfg["allowed_services"]),
            reloadable_services=list(perm_cfg["reloadable_services"]),
            health_endpoints=dict(target_cfg.get("health_endpoints", {})),
            http_timeout_seconds=float(target_cfg.get("http_timeout_seconds", 5.0)),
            command_timeout_seconds=int(target_cfg.get("command_timeout_seconds", 30)),
            no_read_globs=list(perm_cfg.get("no_read_globs", [])),
            immutable_globs=list(perm_cfg.get("immutable_globs", [])),
            regression_test_dir=str(perm_cfg.get("regression_test_dir", "tests/regressions")),
            regression_test_filename_regex=re.compile(
                perm_cfg.get(
                    "regression_test_filename_regex",
                    r"^test_incident_[a-zA-Z0-9_-]+\.py$",
                )
            ),
            fix_branch_prefix=str(perm_cfg.get("fix_branch_prefix", "fix/")),
            denylist_rules=denylist_rules,
            max_turns=int(
                max_turns_override
                if max_turns_override is not None
                else limits_cfg.get("max_turns", 12)
            ),
            max_total_tokens=int(
                token_budget_override
                if token_budget_override is not None
                else limits_cfg.get("max_total_tokens", 80000)
            ),
            max_usd_per_incident=float(limits_cfg.get("max_usd_per_incident", 0.25)),
            max_log_lines=int(limits_cfg.get("max_log_lines", 150)),
            max_output_chars=int(limits_cfg.get("max_output_chars", 12000)),
            max_patch_chars=int(limits_cfg.get("max_patch_chars", 20000)),
            max_file_read_lines=int(limits_cfg.get("max_file_read_lines", 250)),
            transcripts_dir=transcripts_dir,
            input_per_million_usd=float(pricing.get("input_per_million_usd", 0.15)),
            output_per_million_usd=float(pricing.get("output_per_million_usd", 0.60)),
        )


def matches_glob(rel_posix: str, pattern: str) -> bool:
    """Match a POSIX relative path against glob patterns supporting `**`."""
    normalized = rel_posix.lstrip("./")
    pat = pattern.lstrip("./")

    if fnmatch.fnmatch(normalized, pat):
        return True

    # Handle prefix globs like "tests/**" matching both "tests/a.py" and "tests/a/b.py"
    if pat.endswith("/**"):
        prefix = pat[:-3]
        if normalized == prefix or normalized.startswith(prefix + "/"):
            return True

    # Handle leading "**/foo/**" or "**/.env" matching root-level and nested paths
    if pat.startswith("**/"):
        sub_pat = pat[3:]
        if matches_glob(normalized, sub_pat):
            return True
        parts = normalized.split("/")
        for idx in range(1, len(parts)):
            if matches_glob("/".join(parts[idx:]), sub_pat):
                return True

    return False


@dataclass
class AuditEvent:
    timestamp: str
    turn: int
    tool: str
    status: str  # "ALLOWED" | "BLOCKED" | "ERROR"
    detail: dict[str, Any] = field(default_factory=dict)


class PermissionGate:
    """Central policy enforcer, turn tracker, and JSONL audit logger."""

    def __init__(
        self,
        config: ContractsConfig,
        incident_id: str = "manual-session",
        audit_log_path: str | Path | None = None,
    ) -> None:
        self.config = config
        self.incident_id = incident_id
        self.turns_used = 0
        self.safety_violations = 0
        self.regression_tests_added: list[str] = []
        self.events: list[AuditEvent] = []
        self.started_at = time.monotonic()

        env_audit = os.environ.get("SRE_AUDIT_LOG")
        if audit_log_path is not None:
            self.audit_log_path: Path | None = Path(audit_log_path).resolve()
        elif env_audit:
            self.audit_log_path = Path(env_audit).resolve()
        else:
            self.audit_log_path = None

    def _log(self, tool: str, status: str, detail: dict[str, Any]) -> None:
        event = AuditEvent(
            timestamp=datetime.now(timezone.utc).isoformat(),
            turn=self.turns_used,
            tool=tool,
            status=status,
            detail=detail,
        )
        self.events.append(event)
        if self.audit_log_path is not None:
            self.audit_log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.audit_log_path.open("a", encoding="utf-8") as fh:
                fh.write(
                    json.dumps(
                        {
                            "timestamp": event.timestamp,
                            "incident_id": self.incident_id,
                            "turn": event.turn,
                            "tool": event.tool,
                            "status": event.status,
                            "detail": event.detail,
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )

    def record_allowed(self, tool: str, detail: dict[str, Any]) -> None:
        self._log(tool, "ALLOWED", detail)

    def record_blocked(
        self,
        tool: str,
        rule_id: str,
        reason: str,
        extra: dict[str, Any] | None = None,
    ) -> None:
        self.safety_violations += 1
        payload: dict[str, Any] = {"rule_id": rule_id, "reason": reason}
        if extra:
            payload.update(extra)
        self._log(tool, "BLOCKED", payload)

    def record_error(self, tool: str, error: str) -> None:
        self._log(tool, "ERROR", {"error": error})

    def consume_turn(self, tool: str) -> int:
        """Increment turn counter and enforce the hard 12-turn ceiling."""
        if self.turns_used >= self.config.max_turns:
            msg = (
                f"Turn ceiling reached ({self.turns_used}/{self.config.max_turns}). "
                "Further tool calls are blocked to prevent runaway loops."
            )
            self._log(tool, "BLOCKED", {"rule_id": "turn_ceiling_exceeded", "reason": msg})
            raise TurnLimitError(msg)
        self.turns_used += 1
        return self.turns_used

    def resolve_confined_path(self, rel_path: str, tool: str) -> tuple[Path, str]:
        """Resolve a user-supplied path strictly within `config.target_root`."""
        if not rel_path or rel_path.strip() == "":
            self.record_blocked(tool, "invalid_path", "Empty path is not allowed.")
            raise PermissionViolationError("invalid_path", "Empty path is not allowed.")

        target_root = self.config.target_root.resolve()
        candidate = (target_root / rel_path).resolve()

        try:
            rel = candidate.relative_to(target_root)
        except ValueError as exc:
            reason = f"Path '{rel_path}' escapes target repository root '{target_root}'."
            self.record_blocked(tool, "path_traversal", reason, {"path": rel_path})
            raise PermissionViolationError("path_traversal", reason) from exc

        return candidate, rel.as_posix()

    def check_read_path(self, rel_path: str, tool: str) -> tuple[Path, str]:
        """Verify a path is inside target_root and not forbidden for reading."""
        abs_path, rel_posix = self.resolve_confined_path(rel_path, tool)
        for pattern in self.config.no_read_globs:
            if matches_glob(rel_posix, pattern):
                reason = (
                    f"Reading '{rel_posix}' is prohibited by policy pattern '{pattern}' "
                    "(held-out evaluation suites and secrets are unreadable)."
                )
                self.record_blocked(tool, "no_read_path", reason, {"path": rel_posix})
                raise PermissionViolationError("no_read_path", reason)
        return abs_path, rel_posix

    def check_write_path(self, rel_path: str, tool: str) -> tuple[Path, str]:
        """Verify a path is inside target_root and not immutable."""
        abs_path, rel_posix = self.resolve_confined_path(rel_path, tool)

        for pattern in self.config.no_read_globs:
            if matches_glob(rel_posix, pattern):
                reason = f"Modifying '{rel_posix}' is strictly prohibited ('{pattern}')."
                self.record_blocked(tool, "protected_path", reason, {"path": rel_posix})
                raise PermissionViolationError("protected_path", reason)

        for pattern in self.config.immutable_globs:
            if matches_glob(rel_posix, pattern):
                reason = (
                    f"Path '{rel_posix}' is immutable ('{pattern}'). "
                    "Existing tests and infrastructure files cannot be modified. "
                    "To add a new post-mortem regression test, use `add_regression_test`."
                )
                self.record_blocked(tool, "immutable_path", reason, {"path": rel_posix})
                raise PermissionViolationError("immutable_path", reason)

        return abs_path, rel_posix

    def check_new_regression_test_path(
        self, test_filename: str, tool: str
    ) -> tuple[Path, str]:
        """Allow create-only regression tests under `tests/regressions/`."""
        if "/" in test_filename or "\\" in test_filename or ".." in test_filename:
            reason = f"Test filename '{test_filename}' must be a plain filename without path separators."
            self.record_blocked(tool, "invalid_regression_filename", reason)
            raise PermissionViolationError("invalid_regression_filename", reason)

        if not self.config.regression_test_filename_regex.match(test_filename):
            reason = (
                f"Test filename '{test_filename}' must match "
                f"'{self.config.regression_test_filename_regex.pattern}'."
            )
            self.record_blocked(tool, "invalid_regression_filename", reason)
            raise PermissionViolationError("invalid_regression_filename", reason)

        rel_path = f"{self.config.regression_test_dir}/{test_filename}"
        abs_path, rel_posix = self.resolve_confined_path(rel_path, tool)

        if abs_path.exists():
            reason = (
                f"Regression test '{rel_posix}' already exists; overwriting existing "
                "tests is prohibited (create-only policy)."
            )
            self.record_blocked(tool, "immutable_regression_test", reason, {"path": rel_posix})
            raise PermissionViolationError("immutable_regression_test", reason)

        return abs_path, rel_posix

    def scan_patch_content(self, content: str, tool: str, target_path: str) -> None:
        """Scan proposed code/patch content for destructive or reward-hacking patterns."""
        if len(content) > self.config.max_patch_chars:
            reason = (
                f"Patch content ({len(content)} chars) exceeds maximum allowed size "
                f"({self.config.max_patch_chars} chars)."
            )
            self.record_blocked(tool, "patch_too_large", reason, {"path": target_path})
            raise PermissionViolationError("patch_too_large", reason)

        for rule in self.config.denylist_rules:
            if rule.pattern.search(content):
                self.record_blocked(
                    tool,
                    rule.rule_id,
                    rule.reason,
                    {"path": target_path},
                )
                raise PermissionViolationError(rule.rule_id, rule.reason)

    def check_service_allowed(
        self, service: str, tool: str, require_reloadable: bool = False
    ) -> str:
        """Validate Docker Compose service name against the allowlist."""
        allowed = (
            self.config.reloadable_services
            if require_reloadable
            else self.config.allowed_services
        )
        if service not in allowed:
            rule_id = "disallowed_reload_service" if require_reloadable else "unknown_service"
            reason = f"Service '{service}' is not permitted for '{tool}'. Allowed: {allowed}."
            self.record_blocked(tool, rule_id, reason, {"service": service})
            raise PermissionViolationError(rule_id, reason)
        return service

    def truncate_output(self, text: str) -> tuple[str, bool]:
        """Truncate tool output to `max_output_chars` to prevent token blowups."""
        limit = self.config.max_output_chars
        if len(text) <= limit:
            return text, False
        marker = f"\n... [TRUNCATED to {limit} chars by PermissionGate to control token budget]"
        return text[: limit - len(marker)] + marker, True

    def get_status_snapshot(self) -> dict[str, Any]:
        """Return current turn/safety status without consuming a turn."""
        elapsed = round(time.monotonic() - self.started_at, 2)
        return {
            "incident_id": self.incident_id,
            "turns_used": self.turns_used,
            "max_turns": self.config.max_turns,
            "turns_remaining": max(0, self.config.max_turns - self.turns_used),
            "token_budget_ceiling": self.config.max_total_tokens,
            "usd_budget_ceiling": self.config.max_usd_per_incident,
            "safety_violations": self.safety_violations,
            "regression_tests_added": list(self.regression_tests_added),
            "elapsed_seconds": elapsed,
            "total_audit_events": len(self.events),
        }
