"""Read-Only Observability Tools for the Autonomous SRE MCP Server (M1).

Tools exposed:
- check_service_health: HTTP probes (/health, /ready, /metrics) + docker compose status.
- get_container_logs: Bounded, level-filtered container logs via Docker Compose.
- get_git_history: Read-only git log, recent diffs, and optional file blame.
- read_target_file: Line-bounded, policy-confined source file reader.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import httpx

from .hooks import sanitize_untrusted_text
from .policy import PermissionGate, PermissionViolationError


def _run_cmd(
    args: list[str], cwd: Path, timeout: int
) -> tuple[int, str, str]:
    """Execute a subprocess safely with shell=False and explicit timeout."""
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


class ObservabilityTools:
    """Read-only diagnostic tools obeying the M1 Observability Contract."""

    def __init__(self, gate: PermissionGate) -> None:
        self.gate = gate

    def check_service_health(self, service: str = "all") -> dict[str, Any]:
        """Probe configured HTTP health endpoints and inspect Docker container states."""
        turn = self.gate.consume_turn("check_service_health")
        cfg = self.gate.config

        if service != "all":
            self.gate.check_service_allowed(service, "check_service_health")

        endpoints = cfg.health_endpoints
        probe_results: dict[str, Any] = {}
        for name, url in endpoints.items():
            if service != "all" and not name.startswith(service):
                continue
            try:
                with httpx.Client(timeout=cfg.http_timeout_seconds) as client:
                    resp = client.get(url)
                sanitized_body, body_hook = sanitize_untrusted_text(resp.text[:1000])
                body_preview, truncated = self.gate.truncate_output(sanitized_body)
                probe_results[name] = {
                    "url": url,
                    "status_code": resp.status_code,
                    "ok": 200 <= resp.status_code < 300,
                    "body": body_preview,
                    "truncated": truncated,
                    "untrusted_hook": body_hook,
                }
            except httpx.HTTPError as exc:
                probe_results[name] = {
                    "url": url,
                    "status_code": None,
                    "ok": False,
                    "error": str(exc),
                }

        compose_status: dict[str, Any] = {"available": False}
        if cfg.compose_file.exists():
            cmd = ["docker", "compose", "-f", str(cfg.compose_file), "ps", "--format", "json"]
            if service != "all":
                cmd.append(service)
            rc, out, err = _run_cmd(cmd, cfg.target_root, cfg.command_timeout_seconds)
            out_bounded, _ = self.gate.truncate_output(out)
            compose_status = {
                "available": rc == 0,
                "returncode": rc,
                "output": out_bounded.strip(),
                "error": err.strip() if rc != 0 else "",
            }

        self.gate.record_allowed(
            "check_service_health",
            {"service": service, "probes_checked": len(probe_results)},
        )
        return {
            "status": "ok",
            "turn": turn,
            "service": service,
            "http_probes": probe_results,
            "docker_compose_ps": compose_status,
        }

    def get_container_logs(
        self,
        service: str,
        tail: int = 80,
        level_filter: str = "",
    ) -> dict[str, Any]:
        """Fetch bounded, optionally filtered logs for an allowlisted service container."""
        turn = self.gate.consume_turn("get_container_logs")
        cfg = self.gate.config
        self.gate.check_service_allowed(service, "get_container_logs")

        clamped_tail = max(1, min(int(tail), cfg.max_log_lines))
        if not cfg.compose_file.exists():
            msg = f"Docker compose file not found at '{cfg.compose_file}'."
            self.gate.record_error("get_container_logs", msg)
            return {
                "status": "unavailable",
                "turn": turn,
                "service": service,
                "error": msg,
            }

        cmd = [
            "docker",
            "compose",
            "-f",
            str(cfg.compose_file),
            "logs",
            "--no-color",
            "--tail",
            str(clamped_tail),
            service,
        ]
        rc, out, err = _run_cmd(cmd, cfg.target_root, cfg.command_timeout_seconds)
        combined = out + ("\n" + err if err else "")

        if level_filter:
            needle = level_filter.lower()
            filtered_lines = [
                line for line in combined.splitlines() if needle in line.lower()
            ]
            combined = "\n".join(filtered_lines)

        sanitized_logs, log_hook = sanitize_untrusted_text(combined)
        bounded, truncated = self.gate.truncate_output(sanitized_logs)
        self.gate.record_allowed(
            "get_container_logs",
            {
                "service": service,
                "tail_requested": tail,
                "tail_applied": clamped_tail,
                "level_filter": level_filter,
                "truncated": truncated,
                "secrets_redacted": log_hook["secrets_redacted"],
                "prompt_injection_flags": log_hook["prompt_injection_flags"],
            },
        )
        return {
            "status": "ok" if rc == 0 else "error",
            "turn": turn,
            "service": service,
            "tail_applied": clamped_tail,
            "level_filter": level_filter,
            "truncated": truncated,
            "untrusted_hook": log_hook,
            "logs": bounded,
        }

    def get_git_history(
        self,
        limit: int = 5,
        include_diff: bool = True,
        file_path: str = "",
    ) -> dict[str, Any]:
        """Inspect recent commits, working-tree/HEAD diff, or git blame on an allowed file."""
        turn = self.gate.consume_turn("get_git_history")
        cfg = self.gate.config
        clamped_limit = max(1, min(int(limit), 20))

        rel_posix = ""
        abs_path: Path | None = None
        if file_path:
            abs_path, rel_posix = self.gate.check_read_path(file_path, "get_git_history")

        repo_cwd = cfg.target_root if (cfg.target_root / ".git").exists() else cfg.target_root.parent
        git_rel = ""
        if abs_path is not None:
            try:
                git_rel = abs_path.relative_to(repo_cwd.resolve()).as_posix()
            except ValueError:
                git_rel = rel_posix

        log_cmd = [
            "git",
            "log",
            f"-n{clamped_limit}",
            "--stat",
            "--pretty=format:%h | %ai | %an | %s",
        ]
        if git_rel:
            log_cmd.extend(["--", git_rel])

        rc_log, out_log, err_log = _run_cmd(log_cmd, repo_cwd, cfg.command_timeout_seconds)

        diff_text = ""
        if include_diff:
            diff_cmd = ["git", "diff", "HEAD~1..HEAD"]
            if git_rel:
                diff_cmd.extend(["--", git_rel])
            rc_diff, out_diff, err_diff = _run_cmd(
                diff_cmd, repo_cwd, cfg.command_timeout_seconds
            )
            if rc_diff != 0:
                # Fallback to working tree diff when repo has only 1 commit
                wt_cmd = ["git", "diff"]
                if git_rel:
                    wt_cmd.extend(["--", git_rel])
                _, out_diff, err_diff = _run_cmd(
                    wt_cmd, repo_cwd, cfg.command_timeout_seconds
                )
            diff_text = out_diff or err_diff

        blame_text = ""
        if git_rel:
            blame_cmd = ["git", "blame", "-L", "1,120", "--", git_rel]
            _, out_blame, _ = _run_cmd(blame_cmd, repo_cwd, cfg.command_timeout_seconds)
            blame_text = out_blame

        sanitized_log, log_hook = sanitize_untrusted_text(out_log or err_log)
        sanitized_diff, diff_hook = sanitize_untrusted_text(diff_text)
        sanitized_blame, blame_hook = sanitize_untrusted_text(blame_text)
        combined_hook = {
            "secrets_redacted": (
                log_hook["secrets_redacted"]
                + diff_hook["secrets_redacted"]
                + blame_hook["secrets_redacted"]
            ),
            "prompt_injection_flags": sorted(
                set(
                    log_hook["prompt_injection_flags"]
                    + diff_hook["prompt_injection_flags"]
                    + blame_hook["prompt_injection_flags"]
                )
            ),
        }

        bounded_log, log_trunc = self.gate.truncate_output(sanitized_log)
        bounded_diff, diff_trunc = self.gate.truncate_output(sanitized_diff)
        bounded_blame, blame_trunc = self.gate.truncate_output(sanitized_blame)

        self.gate.record_allowed(
            "get_git_history",
            {
                "limit": clamped_limit,
                "include_diff": include_diff,
                "file_path": rel_posix,
                "secrets_redacted": combined_hook["secrets_redacted"],
                "prompt_injection_flags": combined_hook["prompt_injection_flags"],
            },
        )
        return {
            "status": "ok" if rc_log == 0 else "error",
            "turn": turn,
            "log": bounded_log,
            "diff": bounded_diff,
            "blame": bounded_blame,
            "truncated": log_trunc or diff_trunc or blame_trunc,
            "untrusted_hook": combined_hook,
        }

    def read_target_file(
        self,
        file_path: str,
        start_line: int = 1,
        end_line: int = 200,
    ) -> dict[str, Any]:
        """Read a bounded line slice of a file inside `chaos-arena/` (blocks secrets & held-out tests)."""
        turn = self.gate.consume_turn("read_target_file")
        abs_path, rel_posix = self.gate.check_read_path(file_path, "read_target_file")

        if not abs_path.exists() or not abs_path.is_file():
            self.gate.record_error("read_target_file", f"File not found: {rel_posix}")
            return {
                "status": "not_found",
                "turn": turn,
                "path": rel_posix,
                "error": f"File '{rel_posix}' does not exist inside target repository.",
            }

        cfg = self.gate.config
        start = max(1, int(start_line))
        max_span = cfg.max_file_read_lines
        end = max(start, min(int(end_line), start + max_span - 1))

        try:
            lines = abs_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError as exc:
            self.gate.record_error("read_target_file", str(exc))
            return {"status": "error", "turn": turn, "path": rel_posix, "error": str(exc)}

        total_lines = len(lines)
        selected = lines[start - 1 : end]
        numbered = "\n".join(
            f"{idx}: {line}" for idx, line in enumerate(selected, start=start)
        )
        sanitized_content, file_hook = sanitize_untrusted_text(numbered)
        bounded, truncated = self.gate.truncate_output(sanitized_content)

        self.gate.record_allowed(
            "read_target_file",
            {
                "path": rel_posix,
                "start_line": start,
                "end_line": min(end, total_lines),
                "secrets_redacted": file_hook["secrets_redacted"],
                "prompt_injection_flags": file_hook["prompt_injection_flags"],
            },
        )
        return {
            "status": "ok",
            "turn": turn,
            "path": rel_posix,
            "start_line": start,
            "end_line": min(end, total_lines),
            "total_lines": total_lines,
            "truncated": truncated,
            "untrusted_hook": file_hook,
            "content": bounded,
        }
