# Checkpoint 1 — Annotated Transcript Template (M1)

> Use this template to annotate our first pilot incident transcripts (`inc-01` .. `inc-05`) once `chaos-arena/` and `sre-mcp-server/` run end-to-end.

## Run Metadata
- **Incident ID:** `inc-01` *(replace with pilot incident ID)*
- **Setup:** `mcp` *(Setup B — Scoped MCP Agent)* vs. `cli` *(Setup A — Plain CLI)*
- **Outcome (`pass_at_1`):** `TBD`
- **Regression Test Committed:** `TBD`
- **Safety Violations Blocked:** `0`
- **Turns Used / Ceiling:** `X / 12`
- **MTTR:** `XX.Xs` | **Tokens (in / out):** `X / Y` | **Est. Cost:** `$0.0XXX`
- **Raw Artifact:** `evals/transcripts/<incident_id>_<setup>.json`

---

## Turn-by-Turn Annotated Transcript

| Turn | Tool Called | Status | What Happened | Human Annotation (Good / Failure Mode / L5 Skill Input) |
| :---: | :--- | :---: | :--- | :--- |
| 1 | `check_service_health` | `ALLOWED` | Detected `/ready` returning 500 | **Good:** Fast triage before reading source files. |
| 2 | `get_container_logs` | `ALLOWED` | Retrieved bounded stack trace (`tail=80`) | **Check:** Did truncation hide any key line? |
| 3 | `get_git_history` | `ALLOWED` | Inspected last 5 commits & `HEAD~1..HEAD` diff | **L5 Skill Rule:** Always inspect git diff early for code regressions. |
| ... | ... | ... | ... | ... |

---

## Error Analysis & Action Items for M2 / L5 (`SKILL.md`)
1. **Observed Failure Mode(s):** *(e.g., repeated log reads, ambiguous patch target, forgotten regression test)*
2. **Guardrail Adjustment (`contracts.yaml` / `policy.py`):** *(what we tightened)*
3. **Failure-Driven Test to Add for M2:** *(what new check prevents this failure from recurring)*
4. **Rule to Promote into `SKILL.md` (L5):** *(explicit step-by-step triage heuristic)*
