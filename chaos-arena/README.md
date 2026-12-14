# Chaos Arena — Target Microservice Stack

Dockerized 4-service target system (**OrderFlow**) used as the live incident testbed for **Chaos vs. Agent**.

## Services & Observability Contract

| Compose Service | Container Name | Port | Role |
| :--- | :--- | :---: | :--- |
| `db` | `chaos-arena-db` | `5433` (`5432` internal) | PostgreSQL 16 backing store (`products`, `orders`, `worker_heartbeats`) |
| `api` | `chaos-arena-api` | `8000` | FastAPI service exposing OrderFlow REST API + `/health`, `/ready`, `/metrics` |
| `worker` | `chaos-arena-worker` | — | Background order processor (`SELECT ... FOR UPDATE SKIP LOCKED`) + heartbeat writer |
| `dashboard` | `chaos-arena-dashboard` | `8080` | Independent Live Status Dashboard polling `api` every 2s |

### Standard Endpoints (`api`)

- `GET /health` — Liveness probe (`200 OK` if API process is running).
- `GET /ready` — Readiness probe (`200 OK` if PostgreSQL + schema + fresh worker heartbeat are healthy; `503` otherwise).
- `GET /metrics` — JSON telemetry (HTTP request/5xx counts, latency, SQLAlchemy pool stats, order queue breakdown, worker heartbeats).
- `GET /api/v1/products` / `POST /api/v1/products/{id}/restock` — Catalog inventory endpoints.
- `POST /api/v1/orders` / `GET /api/v1/orders` / `GET /api/v1/orders/{id}` — Order creation (atomic stock reservation) and inspection.
- `GET /api/v1/worker/status` — Registered worker heartbeats and TTL freshness.

## Quickstart

From the repository root (`chaos-vs-agent/`):

```bash
# Start all 4 services (zero-config defaults built in)
docker compose -f chaos-arena/docker-compose.yml up -d --build

# Check container health status
docker compose -f chaos-arena/docker-compose.yml ps

# Stream structured JSON logs for a specific service
docker compose -f chaos-arena/docker-compose.yml logs -f api worker

# Stop and wipe database state cleanly between chaos runs
docker compose -f chaos-arena/docker-compose.yml down -v
```

Once running:
- **Live Status Dashboard:** http://localhost:8080
- **API Interactive Docs (Swagger):** http://localhost:8000/docs
- **Readiness Probe:** http://localhost:8000/ready
- **Live Metrics:** http://localhost:8000/metrics
