# Task 1 Guide: `chaos-arena/` Docker Compose Microservice Stack

> **Project:** Chaos vs. Agent — Autonomous Incident Diagnosis & Safe Remediation via MCP  
> **Milestone / Task:** M1 — Task 1 (Andrei Gospodaru)  
> **Git Branch:** `andrei/chaos-arena-stack`  
> **Goal of this document:** Explain **everything built for Task 1**, **why every design decision was made**, **every technical concept you need to learn and understand**, and **how to explain/defend this stack during your M3 15-minute live audit**.

---

## Table of Contents

1. [What Was Built (Executive Summary)](#1-what-was-built-executive-summary)
2. [System Architecture & Runtime Flow](#2-system-architecture--runtime-flow)
3. [File-by-File Code Walkthrough](#3-file-by-file-code-walkthrough)
4. [Key Architectural Decisions (And Why They Matter)](#4-key-architectural-decisions-and-why-they-matter)
5. [What You Need to Learn & Understand (Study Guide)](#5-what-you-need-to-learn--understand-study-guide)
6. [How This Stack Prepares You for the 15 Future Outages (M1 & M2)](#6-how-this-stack-prepares-you-for-the-15-future-outages-m1--m2)
7. [Hands-On Lab: Run, Inspect & Break It Yourself](#7-hands-on-lab-run-inspect--break-it-yourself)
8. [M3 15-Minute Audit Prep — Likely Questions & Strong Answers](#8-m3-15-minute-audit-prep--likely-questions--strong-answers)
9. [Verification Status & Next Steps (Sync with Denis + Task 2)](#9-verification-status--next-steps-sync-with-denis--task-2)

---

## 1. What Was Built (Executive Summary)

For **M1 Task 1** in `README.md`:

> *Build the Docker Compose stack in `chaos-arena/` (Python FastAPI service + PostgreSQL/SQLite + background worker + live Status Dashboard).*

We built **OrderFlow**, a complete 4-container local microservice testbed inside `chaos-arena/` that satisfies your **Observability Contract** with Denis (`api`, `worker`, `db`, `dashboard` + `/health`, `/ready`, `/metrics` + structured JSON logs) and boots with zero manual configuration via:

```bash
docker compose -f chaos-arena/docker-compose.yml up -d --build
```

### The 4 Containers at a Glance

| Compose Service | Container Name | Host Port | Tech Stack | Responsibility |
| :--- | :--- | :---: | :--- | :--- |
| **`db`** | `chaos-arena-db` | `5433` (`5432` internal) | PostgreSQL 16 (`postgres:16-alpine`) | Stores `products`, `orders`, and `worker_heartbeats` with ACID transactions and `CHECK`/FK constraints |
| **`api`** | `chaos-arena-api` | `8000` | Python 3.12 + FastAPI + SQLAlchemy 2.0 + `psycopg` | Exposes REST API (`/api/v1/*`), atomic stock reservation, pricing logic, and `/health`, `/ready`, `/metrics` |
| **`worker`** | `chaos-arena-worker` | — | Python 3.12 + SQLAlchemy 2.0 (shared image with `api`) | Polls PostgreSQL for `pending` orders via `FOR UPDATE SKIP LOCKED`, validates totals, fulfills orders, writes live heartbeats |
| **`dashboard`** | `chaos-arena-dashboard` | `8080` | Python 3.12 + FastAPI + `httpx` + Vanilla HTML/CSS/JS | Independent SRE Mission Control UI polling `api` every 2s, showing GREEN/AMBER/RED status, metrics, recent orders, and a live state-transition timeline |

---

## 2. System Architecture & Runtime Flow

### Container & Network Topology

All 4 containers run inside a private Docker bridge network named `chaos-net`. Inside this network, Docker's built-in DNS lets containers reach each other by Compose service name (for example, `api` connects to PostgreSQL at host `db:5432`, and `dashboard` calls `http://api:8000`).

```mermaid
flowchart LR
    User["Browser / curl / pytest / MCP"] -->|":8080"| Dash["dashboard\n(chaos-arena-dashboard)\nIndependent Monitoring Plane"]
    User -->|":8000"| API["api\n(chaos-arena-api)\nFastAPI + Uvicorn"]

    Dash -->|"Polls /health, /ready, /metrics\n/api/v1/products, /api/v1/orders"| API
    API -->|"SQLAlchemy QueuePool\n(pool_size=5, overflow=10)"| DB[("db\n(chaos-arena-db)\nPostgreSQL 16")]
    Worker["worker\n(chaos-arena-worker)\nOrder Processor + Heartbeat"] -->|"FOR UPDATE SKIP LOCKED\n+ Heartbeat Upsert"| DB
    DB --- Vol[("Named Volume:\npgdata")]
```

### End-to-End Order Lifecycle

When a customer (or the Dashboard's **Send Test Order** button, or a future `pytest` test) places an order, here is what happens step by step:

```mermaid
sequenceDiagram
    participant C as Client / Dashboard
    participant A as api (FastAPI)
    participant D as db (PostgreSQL)
    participant W as worker (Background Loop)

    C->>A: POST /api/v1/orders {product_id, quantity}
    A->>D: BEGIN + SELECT * FROM products WHERE id=... FOR UPDATE
    D-->>A: Locked product row (price_cents, stock)
    Note over A: Check stock >= quantity (else 409 Conflict)<br/>Compute total_cents in pricing.py (10% off if qty >= 5)
    A->>D: UPDATE products SET stock = stock - qty<br/>INSERT INTO orders (status='pending') + COMMIT
    D-->>A: Committed Order #ID
    A-->>C: 201 Created (status='pending')

    loop Every 1.0s
        W->>D: SELECT * FROM orders WHERE status='pending'<br/>ORDER BY id ASC LIMIT 1 FOR UPDATE SKIP LOCKED
        D-->>W: Order #ID (locked exclusively by this worker)
        W->>D: UPDATE orders SET status='processing' + COMMIT
        Note over W: Verify product exists & total_cents matches pricing.py<br/>Simulate fulfillment delay (0.25s)
        W->>D: UPDATE orders SET status='completed', processed_at=now()<br/>UPSERT worker_heartbeats (last_seen_at, jobs_processed++)
    end
```

---

## 3. File-by-File Code Walkthrough

```text
chaos-arena/
├── .env.example                 # Documented environment variable defaults
├── docker-compose.yml           # Orchestrates db, api, worker, dashboard + network + volume
├── README.md                    # Quickstart & Observability Contract reference
├── app/
│   ├── .dockerignore            # Keeps __pycache__/.env out of Docker build context
│   ├── Dockerfile               # Shared Python 3.12-slim image used by api and worker
│   ├── requirements.txt         # Pinned dependencies (FastAPI, Uvicorn, SQLAlchemy, psycopg, pydantic-settings)
│   ├── __init__.py              # Package marker
│   ├── config.py                # Typed environment config (pydantic-settings)
│   ├── logging_config.py        # Single-line structured JSON logger (stdout)
│   ├── database.py              # SQLAlchemy engine, QueuePool stats, DB health check
│   ├── models.py                # ORM models: Product, Order, WorkerHeartbeat
│   ├── pricing.py               # Isolated pure-Python pricing & bulk-discount logic
│   ├── seed.py                  # Race-free schema init (pg_advisory_xact_lock) + idempotent catalog seed
│   ├── schemas.py               # Pydantic v2 HTTP request/response schemas
│   ├── main.py                  # FastAPI app: lifespan, observability middleware, probes & REST API
│   └── worker.py                # Background order processor, heartbeat writer & graceful SIGTERM exit
└── dashboard/
    ├── .dockerignore
    ├── Dockerfile               # Lightweight Python 3.12-slim image for the dashboard
    ├── requirements.txt         # FastAPI, Uvicorn, httpx
    ├── main.py                  # Async status aggregator (/api/status) & test-order proxy (/api/test-order)
    └── static/
        ├── index.html           # Mission Control dashboard layout
        ├── styles.css           # Dark-mode SRE color system (GREEN / AMBER / RED states)
        └── app.js               # 2s live polling, card updates, incident timeline & form submit
```

### Deep Dive Into Each Module

#### A. Orchestration (`chaos-arena/docker-compose.yml` & `.env.example`)
- Uses `${VAR:-default}` syntax everywhere so `docker compose -f chaos-arena/docker-compose.yml up -d --build` works immediately on a fresh clone with **no `.env` file required**.
- Defines explicit `healthcheck` directives on **all 4 containers**:
  - `db`: `pg_isready` confirms PostgreSQL accepts connections.
  - `api`: Python `urllib.request` checks `http://127.0.0.1:8000/health`.
  - `worker`: Python checks that `/tmp/worker_heartbeat` exists and was modified within `WORKER_HEARTBEAT_TTL_SECONDS` (15s).
  - `dashboard`: Python `urllib.request` checks `http://127.0.0.1:8080/health`.
- Uses `depends_on: db: condition: service_healthy` for `api` and `worker`, so neither container crashes trying to connect before PostgreSQL finishes initializing.
- Bind-mounts `./app:/code/app` into `api` and `worker` so when the SRE agent patches a file on a fix branch, restarting the container (`docker compose restart api`) picks up the fix in ~1 second without rebuilding the image.

#### B. Configuration & Logging (`app/config.py`, `app/logging_config.py`)
- **`config.py`**: Uses `pydantic_settings.BaseSettings` to load and validate every setting (`DATABASE_URL`, `DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, `DB_POOL_TIMEOUT`, `WORKER_HEARTBEAT_TTL_SECONDS`, `BULK_DISCOUNT_THRESHOLD`, etc.) from environment variables. Cached via `@lru_cache`.
- **`logging_config.py`**: Emits compact single-line JSON logs to `stdout`, e.g.:
  ```json
  {"timestamp": "2026-12-03T20:06:36.290424+00:00", "level": "ERROR", "service": "api", "logger": "chaos_arena.api", "message": "HTTP 5xx response", "event": "http_request", "request_id": "618eca056945", "method": "GET", "path": "/ready", "status_code": 503, "duration_ms": 7.94}
  ```
  Default `uvicorn.access` logs are disabled so our middleware controls logging cleanly.

#### C. Database Layer (`app/database.py`, `app/models.py`, `app/seed.py`)
- **`database.py`**: Builds a SQLAlchemy 2.0 engine configured with `QueuePool` (`pool_size`, `max_overflow`, `pool_timeout`, `pool_pre_ping=True`, `connect_timeout`) for PostgreSQL, plus clean SQLite compatibility for fast local unit testing without Docker. Exposes `get_pool_stats()` for `/metrics` and `check_database_health()` (runs `SELECT 1` AND verifies `products`, `orders`, and `worker_heartbeats` tables actually exist).
- **`models.py`**: Three relational tables with database-enforced integrity:
  1. `products`: `sku` (unique), `price_cents >= 0`, `stock >= 0`.
  2. `orders`: `product_id` (`FOREIGN KEY ... ON DELETE RESTRICT`), `quantity > 0`, `total_cents >= 0`, `status` (`pending`, `processing`, `completed`, `failed`), `error_message`, `processed_at`.
  3. `worker_heartbeats`: `worker_id` (PK), `status`, `last_seen_at`, `jobs_processed`, `jobs_failed`, `current_order_id`.
- **`seed.py`**: Runs `init_db()` on startup with retry logic. On PostgreSQL, it acquires a transaction-scoped advisory lock (`SELECT pg_advisory_xact_lock(424242)`), creates tables, and seeds 5 deterministic products using `INSERT ... ON CONFLICT (sku) DO NOTHING`.

#### D. Domain Logic & FastAPI App (`app/pricing.py`, `app/schemas.py`, `app/main.py`)
- **`pricing.py`**: Pure Python `calculate_order_price()` function returning an immutable `PriceBreakdown` dataclass in integer cents (never floating-point money rounding bugs!). Applies a 10% bulk discount when `quantity >= 5`.
- **`main.py`**:
  - **Observability Middleware**: Assigns/forwards `X-Request-ID`, measures latency in ms, updates thread-safe `HttpMetricsTracker` counters, and **suppresses healthy probe logs** (`/health`, `/ready`, `/metrics` returning `< 400` log at `DEBUG`, while `>= 400` log at `WARNING`/`ERROR`).
  - **Observability Endpoints**:
    - `GET /health`: Liveness probe — always `200 OK` if the FastAPI process is alive.
    - `GET /ready`: Readiness probe — returns `200 OK` ONLY when PostgreSQL (`SELECT 1` + schema check) AND a fresh worker heartbeat (`age <= 15s`) are both healthy; otherwise returns `503 Service Unavailable` with per-component diagnostics.
    - `GET /metrics`: Structured JSON telemetry (uptime, HTTP totals/5xx rate/latency, DB connection pool stats, order counts by status, oldest pending order age, worker heartbeat table).
  - **Business Endpoints**:
    - `GET /api/v1/products`, `GET /api/v1/products/{id}`, `POST /api/v1/products/{id}/restock`
    - `POST /api/v1/orders` (locks product row via `FOR UPDATE`, rejects insufficient stock with `409 Conflict`, reserves stock + creates `pending` order atomically in one transaction)
    - `GET /api/v1/orders`, `GET /api/v1/orders/{id}`
    - `GET /api/v1/worker/status`

#### E. Background Worker (`app/worker.py`)
- Entry point: `python -m app.worker` (reuses the exact same Docker image as `api`!).
- Handles `SIGINT` and `SIGTERM` cleanly so Docker stops drain the current order and mark the heartbeat `"stopped"` instead of abruptly corrupting an in-flight job.
- Continuously updates both PostgreSQL (`worker_heartbeats` table) and `/tmp/worker_heartbeat` (for Docker's container healthcheck).
- Claims pending orders safely using `SELECT ... FROM orders WHERE status = 'pending' ORDER BY id ASC LIMIT 1 FOR UPDATE SKIP LOCKED`, transitions them `pending` → `processing` → `completed` (verifying `total_cents` against `pricing.py` for data integrity!), or marks them `failed` with `error_message` on exception.

#### F. Live Status Dashboard (`dashboard/main.py` & `dashboard/static/*`)
- Runs as a **completely separate container** (`dashboard` on `:8080`).
- `GET /api/status` concurrently fetches `/health`, `/ready`, `/metrics`, `/api/v1/products`, and `/api/v1/orders?limit=15` from `http://api:8000` with a 2.5s timeout using `httpx.AsyncClient` + `asyncio.gather()`.
- Computes a 3-tier system state:
  - **GREEN (`operational`)**: API, DB, Worker, and Pipeline are all healthy.
  - **AMBER (`degraded`)**: API + DB are up, but worker heartbeat is stale, orders are backing up (>15s pending), or failed orders exist.
  - **RED (`outage`)**: API is unreachable/failing or PostgreSQL is down.
- Includes a browser-side **Live Incident & State Timeline** that automatically logs timestamped transitions (e.g., `OPERATIONAL -> OUTAGE`), plus a **Quick Smoke Test** form (`POST /api/test-order`) to place orders directly from the browser.

---

## 4. Key Architectural Decisions (And Why They Matter)

| Decision | What We Chose | Why This Matters for Chaos vs. Agent |
| :--- | :--- | :--- |
| **Database Engine** | PostgreSQL 16 (dedicated `db` container) | Matches the 4-container contract (`api`, `worker`, `db`, `dashboard`). Unlike SQLite, PostgreSQL supports true row-level locking (`FOR UPDATE SKIP LOCKED`), connection pools, deadlocks, and lock contention — essential for your 5 DB/concurrency outages in M2. |
| **Split `/health` vs `/ready`** | Liveness vs. deep dependency readiness | If `db` or `worker` dies, `/health` still tells you the API process is alive, while `/ready` immediately flips to `503` with exact component details. Also catches naive reward-hacking if an agent tries to fake `/health` while DB/worker remain broken. |
| **Probe Log Suppression** | Healthy `/health`, `/ready`, `/metrics` log at `DEBUG`; errors log at `WARNING`/`ERROR` | The Dashboard polls `api` every 2 seconds (150+ requests/min!). Logging every `200 OK` poll at `INFO` would flood container logs and trigger the **runaway token loop risk** highlighted in your M0 proposal. |
| **Monitoring Plane Independence** | `dashboard` has **no** `depends_on: api` | In production SRE, monitoring must never depend on the service it monitors. Even if `api` fails to boot due to a syntax error or bad env var, `dashboard` stays UP and immediately turns RED. |
| **Startup Concurrency Safety** | `pg_advisory_xact_lock` + `ON CONFLICT DO NOTHING` | Both `api` and `worker` boot simultaneously once `db` is healthy. Without an advisory lock, two processes running `CREATE TABLE` + product seeding concurrently can trigger a startup race condition. |
| **Database Integrity Guards** | `CHECK` constraints + `ON DELETE RESTRICT` + integer cents | Prevents negative stock, invalid prices, floating-point rounding drift, and accidental cascading deletes of products referenced by orders. |
| **Fast Patch Reload Loop** | Bind mount `./app:/code/app` + image `COPY` | Fresh `docker compose up --build` works standalone, AND when Denis's MCP server patches code and runs `docker compose restart api`, changes go live in ~1 second — keeping MTTR fast and reproducible. |

---

## 5. What You Need to Learn & Understand (Study Guide)

Make sure you can comfortably explain these 5 topic areas — they directly power your M1/M2 implementation and will come up in your M3 audit.

### 1. Docker & Docker Compose Fundamentals
- **Image vs. Container vs. Service**:
  - A `Dockerfile` builds an immutable **image** (OS + Python 3.12 + installed packages + code).
  - A **container** is a running instance of that image.
  - Notice `api` and `worker` share the **same image** (`./app/Dockerfile`), differentiated only by their `command` (`uvicorn app.main:app` vs. `python -m app.worker`) and environment variables!
- **Docker Compose Networking & Service DNS**:
  - Inside `chaos-net`, containers do **not** talk to `localhost` to reach other containers (`localhost` inside `api` means `api` itself!).
  - Instead, `api` connects to `db:5432`, and `dashboard` connects to `http://api:8000`. Docker resolves service names automatically.
- **Named Volumes vs. Bind Mounts**:
  - `pgdata:/var/lib/postgresql/data` is a **named volume** managed by Docker so database rows survive `docker compose restart`, while `docker compose down -v` wipes it completely for a clean chaos experiment reset!
  - `./app:/code/app` is a **bind mount** mapping your local repo directory into the container for live code edits/patches.
- **Healthchecks & `depends_on: condition: service_healthy`**:
  - Plain `depends_on: [db]` only waits for the container *process* to start, NOT for PostgreSQL to accept SQL queries! Adding `condition: service_healthy` waits until `pg_isready` succeeds.

### 2. FastAPI, ASGI & Observability Patterns
- **ASGI & Uvicorn**: FastAPI is an ASGI web framework run by Uvicorn. Sync route handlers (`def create_order`) run in FastAPI's threadpool (ideal for synchronous SQLAlchemy/psycopg calls), while async handlers (`async def aggregated_status` in `dashboard`) use Python's `asyncio` event loop to make 5 HTTP calls concurrently via `asyncio.gather()`.
- **Lifespan Context Manager (`@asynccontextmanager async def lifespan`)**: Runs setup logic once at server startup (`init_db()`) and cleanup at shutdown. Notice we catch startup DB errors instead of crashing so `/ready` stays reachable and tells the SRE agent *why* the DB failed!
- **Dependency Injection (`db: Session = Depends(get_db)`)**: FastAPI automatically opens a fresh SQLAlchemy session before each request and guarantees `db.close()` runs in the `finally:` block afterward — preventing leaked connections from exhausting the pool.
- **Liveness (`/health`) vs. Readiness (`/ready`)**:
  - **Liveness** answers: *"Is the process alive or deadlocked?"* (never checks external dependencies so a DB outage doesn't cause an infinite restart loop of a healthy API container).
  - **Readiness** answers: *"Can this service actually serve traffic end-to-end right now?"* (checks DB + schema + worker heartbeat).

### 3. PostgreSQL & SQLAlchemy 2.0 Concurrency
- **Connection Pooling (`QueuePool`)**:
  - Opening a new TCP+auth connection to PostgreSQL on every HTTP request is slow. SQLAlchemy keeps `pool_size` (5) persistent connections open, allows up to `max_overflow` (10) temporary burst connections, and raises a timeout error if all 15 connections stay checked out longer than `pool_timeout` (5s).
  - `pool_pre_ping=True` tests stale connections before handing them out, recovering gracefully after a DB restart!
  - **Why you care for M2:** Setting `DB_POOL_SIZE=1, DB_MAX_OVERFLOW=0` or holding connections open without closing them directly simulates **connection pool exhaustion**!
- **Row-Level Locking (`FOR UPDATE` vs. `FOR UPDATE SKIP LOCKED`)**:
  - In `POST /api/v1/orders`, `SELECT ... FROM products WHERE id = ? FOR UPDATE` locks that product row until `COMMIT`. If two requests arrive at the same millisecond for the last item in stock, the second waits for the first to commit so stock can **never** go negative (prevents overselling race conditions).
  - In `worker.py`, `SELECT ... FROM orders WHERE status = 'pending' ... FOR UPDATE SKIP LOCKED` lets multiple workers poll the same `orders` table concurrently without ever processing the same order twice or blocking each other!
- **Advisory Locks (`pg_advisory_xact_lock`)**:
  - Lightweight application-level locks managed by PostgreSQL. The `xact` variant automatically releases on transaction commit/rollback, eliminating any chance of a stuck lock.

### 4. Background Worker Reliability Patterns
- **Heartbeat Pattern**: Because background workers don't serve HTTP endpoints, `worker.py` periodically upserts a timestamp into `worker_heartbeats` (read by `api /ready`) AND writes `/tmp/worker_heartbeat` (read by Docker's healthcheck). If the worker hangs, crashes, or loses DB connectivity, the heartbeat ages past `WORKER_HEARTBEAT_TTL_SECONDS` (15s), flipping `/ready` to `503` and the Dashboard to **AMBER/RED**.
- **Graceful Shutdown (`SIGTERM`)**: When Docker runs `docker compose stop` or `restart`, it sends `SIGTERM` first (waiting 10s before `SIGKILL`). Catching `SIGTERM` lets the worker finish its active order cleanly instead of leaving an order stuck forever in `status = 'processing'`.

### 5. Structured JSON Logging for AI SRE Agents
- Traditional multi-line text logs are noisy and hard to filter reliably.
- Single-line JSON logs with consistent keys (`timestamp`, `level`, `service`, `event`, `request_id`, `order_id`, `duration_ms`, `error`) let Denis's MCP `get_logs` tool filter by `level=ERROR` or `service=worker` cleanly, dramatically reducing **prompt tokens** and **USD cost** per incident!

---

## 6. How This Stack Prepares You for the 15 Future Outages (M1 & M2)

Every single module in `chaos-arena/` was designed so your upcoming `chaos-monkey/` fault injectors can trigger deterministic, realistic incidents across all 3 benchmark categories:

| Outage Category (5 each in M2) | Concrete Faults This Stack Naturally Supports | Observable Symptoms (Logs / Probes / Dashboard) |
| :--- | :--- | :--- |
| **1. Code Regressions** | • Bug in `app/pricing.py` (wrong discount formula / division by zero)<br>• Unhandled exception or broken schema serialization in `app/main.py`<br>• Worker validation mismatch in `app/worker.py` | • `POST /api/v1/orders` returns `500` or wrong `total_cents`<br>• Worker marks orders `failed` with pricing mismatch<br>• Structured JSON traceback in `api` or `worker` logs |
| **2. Config & Dependency Faults** | • Wrong `DATABASE_URL` credentials/port/host<br>• Invalid `BULK_DISCOUNT_RATE` or missing env var<br>• Wrong `DASHBOARD_API_BASE_URL` or `WORKER_HEARTBEAT_TTL_SECONDS=0` | • `/ready` flips to `503` (`database: fail` or `worker: fail`)<br>• Dashboard banner turns RED/AMBER<br>• Connection refused / auth errors in container logs |
| **3. Database & Concurrency Bottlenecks** | • Connection pool exhaustion (`DB_POOL_SIZE=1`, `DB_MAX_OVERFLOW=0` + leaked/slow queries)<br>• Row lock contention / explicit DB deadlock (`FOR UPDATE` held open on `products` or `orders`)<br>• Worker stall / crash leaving orders stuck in `pending` or `processing` | • `/metrics` shows `checked_out == pool_size + max_overflow`<br>• `oldest_pending_age_seconds` climbs steadily<br>• Worker heartbeat goes stale -> `/ready` returns `503` |

---

## 7. Hands-On Lab: Run, Inspect & Break It Yourself

Once you start **Docker Desktop** on Windows, run this 5-minute walkthrough from `chaos-vs-agent/` in PowerShell:

### Step 1: Boot the Stack
```powershell
cd C:\Users\Andrei\Desktop\agentic_coding\assignments\project\chaos-vs-agent
docker compose -f chaos-arena/docker-compose.yml up -d --build
docker compose -f chaos-arena/docker-compose.yml ps
```
Wait ~10–15 seconds until all 4 containers show `(healthy)`.

### Step 2: Explore the Live Stack
1. Open the **Live Status Dashboard**: http://localhost:8080 — you should see a **GREEN `ALL SYSTEMS OPERATIONAL`** banner and 5 seeded catalog products.
2. Open **FastAPI Swagger UI**: http://localhost:8000/docs.
3. Inspect the 3 observability endpoints in PowerShell:
   ```powershell
   Invoke-RestMethod http://localhost:8000/health
   Invoke-RestMethod http://localhost:8000/ready
   Invoke-RestMethod http://localhost:8000/metrics | ConvertTo-Json -Depth 5
   ```
4. Submit a test order directly from the Dashboard (try quantity `2` and quantity `5` to see the 10% bulk discount!) and watch it transition `pending` → `processing` → `completed` while stock drops and worker `Processed` increments!

### Step 3: Run 2 Mini-Chaos Experiments (Feel How Observability Works!)
- **Experiment A — Kill the Worker:**
  ```powershell
  docker compose -f chaos-arena/docker-compose.yml stop worker
  ```
  Wait ~16 seconds (past the 15s heartbeat TTL). Watch:
  - `http://localhost:8000/ready` flips from `200 OK` to `503 Service Unavailable` (`worker: fail`).
  - The Dashboard banner turns **AMBER (`SYSTEM DEGRADED`)** and logs the transition in the Incident Timeline!
  - Orders submitted now stay `pending` while `Oldest Pending Age` ticks upward.
  - Restart the worker (`docker compose -f chaos-arena/docker-compose.yml start worker`) and watch queued orders drain and the Dashboard return to **GREEN**!

- **Experiment B — Kill the Database:**
  ```powershell
  docker compose -f chaos-arena/docker-compose.yml stop db
  ```
  Watch the Dashboard stay completely online while turning **RED (`OUTAGE DETECTED`)**, then recover cleanly when you run `docker compose -f chaos-arena/docker-compose.yml start db` (thanks to `pool_pre_ping=True`)!

### Step 4: Inspect Structured Logs & Clean Reset
```powershell
docker compose -f chaos-arena/docker-compose.yml logs --tail=30 api worker
# Full clean reset (wipes PostgreSQL volume)
docker compose -f chaos-arena/docker-compose.yml down -v
```

---

## 8. M3 15-Minute Audit Prep — Likely Questions & Strong Answers

1. **Q: Why did you separate `/health` and `/ready` instead of having one health endpoint?**  
   *A:* `/health` is a liveness probe checking only whether the FastAPI process is alive; `/ready` is a readiness probe that verifies PostgreSQL connectivity (`SELECT 1`), required schema tables, and a fresh background worker heartbeat within the TTL. Separating them prevents cascading restarts during downstream outages and stops an agent from reward-hacking readiness with a static `200 OK`.

2. **Q: How do you prevent container logs from blowing up the SRE agent's token budget?**  
   *A:* First, all services emit compact single-line JSON logs with structured keys (`event`, `service`, `request_id`, `duration_ms`). Second, our middleware logs healthy probe polls (`/health`, `/ready`, `/metrics` returning `< 400`) at `DEBUG` instead of `INFO`, so the Dashboard's 2-second polling loop doesn't drown out actual error signals.

3. **Q: Why does `dashboard` run as its own container with no `depends_on: api`?**  
   *A:* Monitoring must be decoupled from the system under test. Because `dashboard` polls `api` server-side with a short 2.5s timeout and doesn't depend on `api` being healthy to start, the UI stays up and visibly turns RED even when `api` crashes on boot.

4. **Q: How does your stack prevent race conditions when two requests order the last item, or when multiple workers poll orders?**  
   *A:* `POST /api/v1/orders` uses PostgreSQL row-level locking (`SELECT ... FOR UPDATE`) inside a single transaction to atomically verify and decrement stock before inserting the order. The worker uses `SELECT ... FOR UPDATE SKIP LOCKED`, allowing concurrent workers to claim distinct pending orders without blocking or double-processing.

5. **Q: What happens when both `api` and `worker` start at the exact same second on a fresh database?**  
   *A:* Both call `init_db()`, which acquires PostgreSQL's transaction-scoped advisory lock (`pg_advisory_xact_lock(424242)`) before running `create_all` and `INSERT ... ON CONFLICT (sku) DO NOTHING`. That guarantees race-free, idempotent initialization with zero leaked locks.

6. **Q: How does the worker recover or avoid data corruption if Docker stops it mid-job?**  
   *A:* `worker.py` traps `SIGTERM` and `SIGINT`, sets `self.running = False`, finishes the in-flight order cleanly, and writes `status='stopped'` to `worker_heartbeats` before exiting.

7. **Q: Why did you store prices in integer cents (`price_cents`, `total_cents`) instead of floats?**  
   *A:* IEEE-754 binary floats introduce rounding errors (e.g., `0.1 + 0.2 != 0.3`). Integer cents make financial assertions in our held-out functional and data-integrity tests 100% deterministic.

8. **Q: How do you guarantee reproducible clean resets between benchmark runs?**  
   *A:* All database state lives in the named Docker volume `pgdata`. Running `docker compose -f chaos-arena/docker-compose.yml down -v` destroys the volume, and the next `up` deterministically recreates the schema and seeds the exact same 5 products.

---

## 9. Verification Status & Next Steps (Sync with Denis + Task 2)

### What Has Been Verified Right Now
- [x] `docker compose -f chaos-arena/docker-compose.yml config` — **Passed** (valid Compose schema, variable defaults, healthchecks, depends_on, network, volumes).
- [x] `python -m compileall chaos-arena/app chaos-arena/dashboard` & `node --check chaos-arena/dashboard/static/app.js` — **Passed** (zero syntax errors).
- [x] Compiled PostgreSQL `INSERT ... ON CONFLICT (sku) DO NOTHING` upsert SQL — **Verified**.
- [x] End-to-end automated smoke verification (in-process FastAPI `TestClient` + SQLite + `OrderWorker` + live `dashboard` proxy):
  - `/health` (`200 OK`), `/ready` (`503` before worker heartbeat → `200` after heartbeat), `/metrics` telemetry.
  - Idempotent catalog seeding (5 products, no duplicates on repeat init).
  - Order creation (normal price, 10% bulk discount for qty ≥ 5, `409 Conflict` on insufficient stock, atomic stock decrement).
  - Worker claiming & completing orders + heartbeat sentinel file creation.
  - Dashboard returning `overall_status = "outage"` when API is down and `"operational"` + working `/api/test-order` proxy when API is live.
- [x] **Live Docker container boot test (`docker compose up -d --build`)** — Verified all 4 live containers (`db` on host port `5433`, `api` on `8000`, `worker`, `dashboard` on `8080`) running and reporting `(healthy)`.

### Sync With Denis (Shared Interface Contract #1 — Observability Contract)
Share `chaos-arena/README.md` with Denis so he can immediately build `sre-mcp-server/` against these exact locked-in names and endpoints:
- **Compose file:** `chaos-arena/docker-compose.yml`
- **Canonical service names:** `db`, `api`, `worker`, `dashboard` (containers: `chaos-arena-<service>`)
- **Probes & Telemetry:** `http://localhost:8000/health`, `/ready`, `/metrics`
- **Log Format:** Single-line JSON on `stdout` (`timestamp`, `level`, `service`, `event`, `message`, ...)

### Next Up: M1 Task 2
Once you've booted `chaos-arena/` in Docker Desktop and confirmed all 4 containers are green, you're ready for **M1 Task 2**:
> *Write the baseline functional `pytest` suite and health-probe endpoints verifying nominal behavior and data integrity* (under `chaos-arena/tests/`, which will then be declared **immutable** in Shared Interface Contract #2!).
