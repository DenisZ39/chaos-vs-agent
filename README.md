# Chaos vs. Agent: Autonomous Incident Diagnosis & Safe Remediation via MCP

**Team:** Denis Zamosteanu & Andrei Gospodaru  
**Institution:** University of Konstanz

## Repository Structure

- `chaos-arena/` — Target Dockerized microservice stack (FastAPI + DB + worker + Status Dashboard & functional `pytest` suite).
- `chaos-monkey/` — Fault-injection harness (15 reproducible production incidents) & automated recovery/cost verifier.
- `sre-mcp-server/` — Custom MCP server (read-only observability tools, permission-gated remediation tools) & custom SRE skills (`SKILL.md`).
- `evals/transcripts/` — Annotated agent transcripts, cost/MTTR logs, and benchmark plots (M1–M3).
