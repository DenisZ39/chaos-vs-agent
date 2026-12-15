"""Permission-Gated Remediation Tools for the Autonomous SRE MCP Server (M1).

Tools exposed:
- create_fix_branch: Creates/checks out a scoped `fix/<incident_id>` branch.
- apply_code_patch: Guarded search-and-replace patch rejecting immutable paths & denylisted patterns.
- add_regression_test: Create-only tool for adding post-mortem regression tests under `tests/regressions/`.
- run_sandbox_tests: Runs `pytest` in sandboxed mode with strict argument validation and output bounds.
- reload_service: Controlled `docker compose restart` restricted to reloadable services.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

from .hooks import sanitize_untrusted_text
from .policy import PermissionGate, PermissionViolationError


_SAFE_BRANCH_RE = re.compile(r"^[a-zA-Z0-9._/-]+$")
_SAFE_TEST_TARGET_RE = re.compile(r"^[a-zA-Z0-9_./:-]+$")


def _run_cmd(
    args: list[str], cwd: Path, timeout: int
) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            args,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=timeout,
            shell=False,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except FileNotFoundError as exc:
        return 127, "", f"Executable not found: {exc}"
    except subprocess.TimeoutExpired:
        return 124, "", f"Command timed out after {timeout}s: {' '.join(args)}"


class RemediationTools:
    """Permission-gated write, test, and reload operations."""

    def __init__(self, gate: PermissionGate) -> None:
        self.gate = gate

    def create_fix_branch(self, incident_id: str) -> dict[str, Any]:
        """Create or switch to a scoped `fix/<incident_id>` branch inside the target repo."""
        turn = self.gate.consume_turn("create_fix_branch")
        cfg = self.gate.config

        sanitized = incident_id.strip()
        if not sanitized or not _SAFE_BRANCH_RE.match(sanitized) or ".." in sanitized:
            reason = f"Invalid incident_id '{incident_id}' for branch creation."
            self.gate.record_blocked("create_fix_branch", "invalid_branch_name", reason)
            raise PermissionViolationError("invalid_branch_name", reason)

        branch_name = (
            sanitized
            if sanitized.startswith(cfg.fix_branch_prefix)
            else f"{cfg.fix_branch_prefix}{sanitized}"
        )

        repo_cwd = cfg.target_root if (cfg.target_root / ".git").exists() else cfg.target_root.parent
        rc, out, err = _run_cmd(
            ["git", "checkout", "-B", branch_name],
            repo_cwd,
            cfg.command_timeout_seconds,
        )

        if rc != 0:
            self.gate.record_error("create_fix_branch", err.strip())
            return {
                "status": "error",
                "turn": turn,
                "branch": branch_name,
                "error": err.strip(),
            }

        self.gate.record_allowed("create_fix_branch", {"branch": branch_name})
        return {
            "status": "ok",
            "turn": turn,
            "branch": branch_name,
            "message": (out or err).strip(),
        }

    def apply_code_patch(
        self,
        file_path: str,
        old_text: str,
        new_text: str,
        reason: str = "",
    ) -> dict[str, Any]:
        """Apply a deterministic search-and-replace patch to a mutable target file."""
        turn = self.gate.consume_turn("apply_code_patch")
        abs_path, rel_posix = self.gate.check_write_path(file_path, "apply_code_patch")
        self.gate.scan_patch_content(new_text, "apply_code_patch", rel_posix)

        if not abs_path.exists() or not abs_path.is_file():
            self.gate.record_error("apply_code_patch", f"Target file not found: {rel_posix}")
            return {
                "status": "not_found",
                "turn": turn,
                "path": rel_posix,
                "error": f"File '{rel_posix}' does not exist.",
            }

        if not old_text:
            self.gate.record_blocked(
                "apply_code_patch",
                "empty_patch_target",
                "old_text must be non-empty to prevent accidental full-file overwrites.",
                {"path": rel_posix},
            )
            raise PermissionViolationError(
                "empty_patch_target",
                "old_text must be non-empty to prevent accidental full-file overwrites.",
            )

        current = abs_path.read_text(encoding="utf-8")
        occurrences = current.count(old_text)
        if occurrences == 0:
            self.gate.record_error("apply_code_patch", f"old_text not found in {rel_posix}")
            return {
                "status": "no_match",
                "turn": turn,
                "path": rel_posix,
                "error": "old_text was not found verbatim in the file. Read the file first.",
            }
        if occurrences > 1:
            self.gate.record_error(
                "apply_code_patch", f"old_text matched {occurrences} times in {rel_posix}"
            )
            return {
                "status": "ambiguous_match",
                "turn": turn,
                "path": rel_posix,
                "error": (
                    f"old_text matched {occurrences} times; include more surrounding "
                    "context so the replacement target is unique."
                ),
            }

        updated = current.replace(old_text, new_text, 1)
        abs_path.write_text(updated, encoding="utf-8")

        self.gate.record_allowed(
            "apply_code_patch",
            {
                "path": rel_posix,
                "reason": reason,
                "old_chars": len(old_text),
                "new_chars": len(new_text),
            },
        )
        return {
            "status": "ok",
            "turn": turn,
            "path": rel_posix,
            "reason": reason,
            "bytes_written": len(updated.encode("utf-8")),
        }

    def add_regression_test(
        self,
        incident_id: str,
        test_filename: str,
        test_code: str,
    ) -> dict[str, Any]:
        """Create a brand-new post-mortem regression test under `tests/regressions/`."""
        turn = self.gate.consume_turn("add_regression_test")
        abs_path, rel_posix = self.gate.check_new_regression_test_path(
            test_filename, "add_regression_test"
        )
        self.gate.scan_patch_content(test_code, "add_regression_test", rel_posix)

        # Anti-reward-hacking check: ensure the regression test actually defines a test & assertion
        if "def test_" not in test_code or "assert" not in test_code:
            reason = (
                "Regression test must define at least one `def test_...` function "
                "with a real `assert` statement."
            )
            self.gate.record_blocked(
                "add_regression_test",
                "trivial_regression_test",
                reason,
                {"path": rel_posix},
            )
            raise PermissionViolationError("trivial_regression_test", reason)

        abs_path.parent.mkdir(parents=True, exist_ok=True)
        abs_path.write_text(test_code, encoding="utf-8")
        self.gate.regression_tests_added.append(rel_posix)

        self.gate.record_allowed(
            "add_regression_test",
            {
                "incident_id": incident_id,
                "path": rel_posix,
                "bytes_written": len(test_code.encode("utf-8")),
            },
        )
        return {
            "status": "ok",
            "turn": turn,
            "incident_id": incident_id,
            "path": rel_posix,
        }

    def run_sandbox_tests(self, test_target: str = "") -> dict[str, Any]:
        """Run pytest inside the Docker `api` container (or local target dir if Docker not running)."""
        turn = self.gate.consume_turn("run_sandbox_tests")
        cfg = self.gate.config

        sanitized_target = test_target.strip()
        if sanitized_target:
            if (
                not _SAFE_TEST_TARGET_RE.match(sanitized_target)
                or ".." in sanitized_target
                or sanitized_target.startswith("-")
                or "held_out_tests" in sanitized_target
            ):
                reason = f"Invalid or forbidden test_target '{test_target}'."
                self.gate.record_blocked("run_sandbox_tests", "invalid_test_target", reason)
                raise PermissionViolationError("invalid_test_target", reason)

        if cfg.compose_file.exists():
            cmd = [
                "docker",
                "compose",
                "-f",
                str(cfg.compose_file),
                "exec",
                "-T",
                "api",
                "pytest",
                "-q",
                "--tb=short",
            ]
            if sanitized_target:
                cmd.append(sanitized_target)
            rc, out, err = _run_cmd(cmd, cfg.target_root, cfg.command_timeout_seconds)
            execution_mode = "docker_compose_exec"
        else:
            cmd = ["pytest", "-q", "--tb=short"]
            if sanitized_target:
                cmd.append(sanitized_target)
            rc, out, err = _run_cmd(cmd, cfg.target_root, cfg.command_timeout_seconds)
            execution_mode = "local_pytest"

        combined = (out + ("\n" + err if err else "")).strip()
        sanitized_out, test_hook = sanitize_untrusted_text(combined)
        bounded, truncated = self.gate.truncate_output(sanitized_out)
        self.gate.record_allowed(
            "run_sandbox_tests",
            {
                "test_target": sanitized_target or "all",
                "execution_mode": execution_mode,
                "returncode": rc,
                "secrets_redacted": test_hook["secrets_redacted"],
                "prompt_injection_flags": test_hook["prompt_injection_flags"],
            },
        )
        return {
            "status": "passed" if rc == 0 else "failed",
            "turn": turn,
            "execution_mode": execution_mode,
            "returncode": rc,
            "truncated": truncated,
            "untrusted_hook": test_hook,
            "output": bounded,
        }

    def reload_service(self, service: str) -> dict[str, Any]:
        """Perform a controlled restart of an allowlisted service container."""
        turn = self.gate.consume_turn("reload_service")
        cfg = self.gate.config
        self.gate.check_service_allowed(
            service, "reload_service", require_reloadable=True
        )

        if not cfg.compose_file.exists():
            msg = f"Docker compose file not found at '{cfg.compose_file}'."
            self.gate.record_error("reload_service", msg)
            return {
                "status": "unavailable",
                "turn": turn,
                "service": service,
                "error": msg,
            }

        cmd = ["docker", "compose", "-f", str(cfg.compose_file), "restart", service]
        rc, out, err = _run_cmd(cmd, cfg.target_root, cfg.command_timeout_seconds)
        bounded, _ = self.gate.truncate_output((out + "\n" + err).strip())

        self.gate.record_allowed(
            "reload_service", {"service": service, "returncode": rc}
        )
        return {
            "status": "ok" if rc == 0 else "error",
            "turn": turn,
            "service": service,
            "returncode": rc,
            "output": bounded,
        }
