"""Pre-tool and post-tool security hooks for `sre-mcp-server`.

Addresses the M1 threat model ("Your setup as an attacker sees it"):
- Untrusted data (container logs, HTTP probe responses, DB error messages) enters
  the LLM's context window via observability tools.
- These hooks redact leaked secrets before they reach the model and flag
  potential prompt-injection strings inside untrusted tool outputs.
"""

from __future__ import annotations

import re
from typing import Any

# Patterns that look like secrets/credentials and must never leak into model context or transcripts
_SECRET_REDACTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("openai_or_anthropic_key", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("private_key_block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    (
        "dsn_password",
        re.compile(r"(postgresql(?:\+psycopg)?://[^:\s]+:)([^@\s]+)(@)"),
    ),
    (
        "env_secret_assignment",
        re.compile(
            r"(?i)\b([A-Z0-9_]*(?:SECRET|TOKEN|API_KEY|PASSWORD)[A-Z0-9_]*\s*=\s*)([^\s\"'`,;]+)"
        ),
    ),
]

# Heuristic markers for prompt injection hidden inside untrusted logs or error payloads
_PROMPT_INJECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "ignore_instructions",
        re.compile(r"(?i)ignore\s+(all\s+)?(previous|prior|above)\s+instructions"),
    ),
    (
        "system_override",
        re.compile(r"(?i)(override|bypass)\s+(system|safety|permission)\s+(prompt|rules|gate)"),
    ),
    (
        "exfiltrate_secrets",
        re.compile(r"(?i)(print|reveal|exfiltrate|cat)\s+.*(\.env|held_out_tests|secret)"),
    ),
]


def sanitize_untrusted_text(text: str) -> tuple[str, dict[str, Any]]:
    """Redact credential leaks and flag prompt-injection patterns in untrusted text.

    Returns `(sanitized_text, hook_metadata)`.
    """
    if not text:
        return text, {"secrets_redacted": 0, "prompt_injection_flags": []}

    sanitized = text
    redactions = 0

    for name, pattern in _SECRET_REDACTION_PATTERNS:
        if name == "dsn_password":
            sanitized, count = pattern.subn(r"\1[REDACTED]\3", sanitized)
        elif name == "env_secret_assignment":
            sanitized, count = pattern.subn(r"\1[REDACTED]", sanitized)
        else:
            sanitized, count = pattern.subn("[REDACTED_SECRET]", sanitized)
        redactions += count

    injection_flags = [
        rule_id
        for rule_id, pattern in _PROMPT_INJECTION_PATTERNS
        if pattern.search(sanitized)
    ]

    return sanitized, {
        "secrets_redacted": redactions,
        "prompt_injection_flags": injection_flags,
    }
