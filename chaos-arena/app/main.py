"""FastAPI target microservice for Chaos Arena.

Exposes:
- Standard observability endpoints (/health, /ready, /metrics)
- Functional OrderFlow API (/api/v1/products, /api/v1/orders, /api/v1/worker/status)
"""

from contextlib import asynccontextmanager
from datetime import datetime, timezone
import logging
import threading
import time
from typing import Any
import uuid

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import check_database_health, get_db, get_pool_stats
from app.logging_config import configure_logging
from app.models import Order, Product, WorkerHeartbeat
from app.pricing import calculate_order_price
from app.schemas import (
    ComponentCheck,
    HealthResponse,
    MetricsResponse,
    OrderCreateRequest,
    OrderOut,
    ProductOut,
    ProductRestockRequest,
    ReadyResponse,
    WorkerStatusOut,
)
from app.seed import init_db

settings = get_settings()
configure_logging(service_name=settings.service_name, level=settings.log_level)
logger = logging.getLogger("chaos_arena.api")

_STARTED_AT = time.monotonic()
_PROBE_PATHS = {"/health", "/ready", "/metrics"}


class HttpMetricsTracker:
    """Thread-safe in-memory HTTP telemetry counters."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.total_requests = 0
        self.api_requests = 0
        self.errors_4xx = 0
        self.errors_5xx = 0
        self.total_latency_ms = 0.0

    def record(self, path: str, status_code: int, duration_ms: float) -> None:
        with self._lock:
            self.total_requests += 1
            if path.startswith("/api/"):
                self.api_requests += 1
            if 400 <= status_code < 500:
                self.errors_4xx += 1
            elif status_code >= 500:
                self.errors_5xx += 1
            self.total_latency_ms += duration_ms

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            avg_latency = (
                round(self.total_latency_ms / self.total_requests, 2)
                if self.total_requests > 0
                else 0.0
            )
            error_rate = (
                round(self.errors_5xx / self.total_requests, 4)
                if self.total_requests > 0
                else 0.0
            )
            return {
                "total_requests": self.total_requests,
                "api_requests": self.api_requests,
                "errors_4xx": self.errors_4xx,
                "errors_5xx": self.errors_5xx,
                "error_rate_5xx": error_rate,
                "avg_latency_ms": avg_latency,
            }


http_metrics = HttpMetricsTracker()


def ensure_utc(dt: datetime) -> datetime:
    """Normalize datetimes from both PostgreSQL (aware) and SQLite (naive) to UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def build_worker_statuses(db: Session, now: datetime) -> list[WorkerStatusOut]:
    """Read worker heartbeats and evaluate freshness against configured TTL."""
    rows = db.scalars(select(WorkerHeartbeat).order_by(WorkerHeartbeat.worker_id.asc())).all()
    results: list[WorkerStatusOut] = []
    for row in rows:
        last_seen = ensure_utc(row.last_seen_at)
        age = max(0.0, (now - last_seen).total_seconds())
        is_fresh = row.status == "running" and age <= settings.worker_heartbeat_ttl_seconds
        results.append(
            WorkerStatusOut(
                worker_id=row.worker_id,
                status=row.status,
                last_seen_at=last_seen,
                heartbeat_age_seconds=round(age, 2),
                is_fresh=is_fresh,
                jobs_processed=row.jobs_processed,
                jobs_failed=row.jobs_failed,
                current_order_id=row.current_order_id,
            )
        )
    return results


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Initialize database schema and seed products on API startup."""
    logger.info("Starting Chaos Arena API service", extra={"event": "service_starting"})
    try:
        init_db()
    except Exception as exc:
        # Keep process alive so /health responds while /ready clearly reports DB failure
        logger.error(
            "Startup database initialization failed; /ready will report unhealthy",
            extra={"event": "db_init_failed", "error": str(exc)},
        )
    yield
    logger.info("Shutting down Chaos Arena API service", extra={"event": "service_stopping"})


app = FastAPI(
    title="Chaos Arena — OrderFlow API",
    description="Target Dockerized microservice for Chaos vs. Agent SRE benchmarks.",
    version="0.1.0",
    lifespan=lifespan,
)


@app.middleware("http")
async def observability_middleware(request: Request, call_next) -> Response:
    """Measure latency, assign request ID, and emit noise-controlled structured logs."""
    request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:12]
    start = time.perf_counter()

    try:
        response = await call_next(request)
    except Exception:
        duration_ms = round((time.perf_counter() - start) * 1000, 2)
        http_metrics.record(request.url.path, 500, duration_ms)
        logger.exception(
            "Unhandled exception during HTTP request",
            extra={
                "event": "http_unhandled_error",
                "request_id": request_id,
                "method": request.method,
                "path": request.url.path,
                "duration_ms": duration_ms,
            },
        )
        raise

    duration_ms = round((time.perf_counter() - start) * 1000, 2)
    response.headers["X-Request-ID"] = request_id
    http_metrics.record(request.url.path, response.status_code, duration_ms)

    log_extra = {
        "event": "http_request",
        "request_id": request_id,
        "method": request.method,
        "path": request.url.path,
        "status_code": response.status_code,
        "duration_ms": duration_ms,
    }
    # Keep healthy probe and dashboard background-poll traffic out of INFO logs so container logs stay concise for MCP agents
    is_quiet_poll = (
        request.url.path in _PROBE_PATHS
        or (request.method == "GET" and request.headers.get("X-Chaos-Dashboard") == "1")
    )
    if is_quiet_poll and response.status_code < 400:
        logger.debug("Probe request served", extra=log_extra)
    elif response.status_code >= 500:
        logger.error("HTTP 5xx response", extra=log_extra)
    elif response.status_code >= 400:
        logger.warning("HTTP 4xx response", extra=log_extra)
    else:
        logger.info("HTTP request served", extra=log_extra)

    return response


# ---------------------------------------------------------------------------
# Observability Contract Endpoints: /health, /ready, /metrics
# ---------------------------------------------------------------------------


@app.get("/health", response_model=HealthResponse, tags=["observability"])
def health_check() -> HealthResponse:
    """Liveness probe: confirms the API process is alive and serving HTTP."""
    return HealthResponse(
        status="ok",
        service=settings.service_name,
        uptime_seconds=round(time.monotonic() - _STARTED_AT, 2),
        timestamp=datetime.now(timezone.utc),
    )


@app.get("/ready", response_model=ReadyResponse, tags=["observability"])
def readiness_check(db: Session = Depends(get_db)) -> JSONResponse:
    """Readiness probe: validates live PostgreSQL health and active worker heartbeat."""
    now = datetime.now(timezone.utc)
    checks: dict[str, ComponentCheck] = {}

    db_ok, db_detail = check_database_health()
    checks["database"] = ComponentCheck(status="ok" if db_ok else "fail", detail=db_detail)

    worker_ok = False
    if db_ok:
        try:
            workers = build_worker_statuses(db, now)
            fresh_workers = [w for w in workers if w.is_fresh]
            if fresh_workers:
                worker_ok = True
                checks["worker"] = ComponentCheck(
                    status="ok",
                    detail=f"{len(fresh_workers)} active worker(s) reporting within {settings.worker_heartbeat_ttl_seconds}s TTL",
                )
            elif workers:
                oldest_age = min(w.heartbeat_age_seconds for w in workers)
                checks["worker"] = ComponentCheck(
                    status="fail",
                    detail=f"Worker heartbeat stale (latest seen {oldest_age:.1f}s ago; TTL={settings.worker_heartbeat_ttl_seconds}s)",
                )
            else:
                checks["worker"] = ComponentCheck(
                    status="fail",
                    detail="No worker heartbeat registered in database",
                )
        except Exception as exc:
            checks["worker"] = ComponentCheck(status="fail", detail=f"Worker check failed: {exc}")
    else:
        checks["worker"] = ComponentCheck(
            status="fail",
            detail="Skipped because database health check failed",
        )

    is_ready = db_ok and worker_ok
    payload = ReadyResponse(
        status="ready" if is_ready else "not_ready",
        service=settings.service_name,
        checks=checks,
        timestamp=now,
    )
    return JSONResponse(
        status_code=status.HTTP_200_OK if is_ready else status.HTTP_503_SERVICE_UNAVAILABLE,
        content=payload.model_dump(mode="json"),
    )


@app.get("/metrics", response_model=MetricsResponse, tags=["observability"])
def metrics(db: Session = Depends(get_db)) -> MetricsResponse:
    """Return structured operational telemetry for Dashboard and MCP inspection."""
    now = datetime.now(timezone.utc)
    order_counts: dict[str, int] = {"pending": 0, "processing": 0, "completed": 0, "failed": 0}
    oldest_pending_age: float | None = None
    workers: list[WorkerStatusOut] = []

    try:
        grouped = db.execute(
            select(Order.status, func.count(Order.id)).group_by(Order.status)
        ).all()
        for order_status, count in grouped:
            order_counts[str(order_status)] = int(count)

        oldest_pending = db.scalar(
            select(func.min(Order.created_at)).where(Order.status == "pending")
        )
        if oldest_pending is not None:
            oldest_pending_age = round(max(0.0, (now - ensure_utc(oldest_pending)).total_seconds()), 2)

        workers = build_worker_statuses(db, now)
    except Exception as exc:
        logger.warning("Partial metrics degradation due to DB error", extra={"event": "metrics_db_error", "error": str(exc)})

    return MetricsResponse(
        service=settings.service_name,
        uptime_seconds=round(time.monotonic() - _STARTED_AT, 2),
        http=http_metrics.snapshot(),
        database_pool=get_pool_stats(),
        orders={
            "counts": order_counts,
            "total": sum(order_counts.values()),
            "oldest_pending_age_seconds": oldest_pending_age,
        },
        workers=workers,
        timestamp=now,
    )


# ---------------------------------------------------------------------------
# Functional Domain API: Products, Orders & Worker Status
# ---------------------------------------------------------------------------


@app.get("/api/v1/products", response_model=list[ProductOut], tags=["products"])
def list_products(db: Session = Depends(get_db)) -> list[Product]:
    """List all catalog products ordered by ID."""
    return list(db.scalars(select(Product).order_by(Product.id.asc())).all())


@app.get("/api/v1/products/{product_id}", response_model=ProductOut, tags=["products"])
def get_product(product_id: int, db: Session = Depends(get_db)) -> Product:
    """Fetch a single product by ID."""
    product = db.get(Product, product_id)
    if product is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Product {product_id} not found")
    return product


@app.post("/api/v1/products/{product_id}/restock", response_model=ProductOut, tags=["products"])
def restock_product(
    product_id: int,
    payload: ProductRestockRequest,
    db: Session = Depends(get_db),
) -> Product:
    """Atomically increment product inventory stock."""
    product = db.scalars(
        select(Product).where(Product.id == product_id).with_for_update()
    ).first()
    if product is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Product {product_id} not found")

    product.stock += payload.delta
    db.commit()
    db.refresh(product)
    logger.info(
        "Product restocked",
        extra={"event": "product_restocked", "product_id": product.id, "delta": payload.delta, "stock": product.stock},
    )
    return product


@app.post("/api/v1/orders", response_model=OrderOut, status_code=status.HTTP_201_CREATED, tags=["orders"])
def create_order(payload: OrderCreateRequest, db: Session = Depends(get_db)) -> Order:
    """Reserve stock atomically, calculate price, and enqueue a pending order for the worker."""
    product = db.scalars(
        select(Product).where(Product.id == payload.product_id).with_for_update()
    ).first()
    if product is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Product {payload.product_id} not found",
        )

    if product.stock < payload.quantity:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Insufficient stock for {product.sku}: requested {payload.quantity}, available {product.stock}",
        )

    breakdown = calculate_order_price(
        unit_price_cents=product.price_cents,
        quantity=payload.quantity,
        bulk_threshold=settings.bulk_discount_threshold,
        discount_rate=settings.bulk_discount_rate,
    )

    product.stock -= payload.quantity
    order = Order(
        product_id=product.id,
        quantity=payload.quantity,
        unit_price_cents=breakdown.unit_price_cents,
        discount_cents=breakdown.discount_cents,
        total_cents=breakdown.total_cents,
        status="pending",
    )
    db.add(order)
    db.commit()
    db.refresh(order)

    logger.info(
        "Order created and enqueued",
        extra={
            "event": "order_created",
            "order_id": order.id,
            "product_id": product.id,
            "quantity": order.quantity,
            "total_cents": order.total_cents,
            "remaining_stock": product.stock,
        },
    )
    return order


@app.get("/api/v1/orders", response_model=list[OrderOut], tags=["orders"])
def list_orders(
    order_status: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=25, ge=1, le=200),
    db: Session = Depends(get_db),
) -> list[Order]:
    """List recent orders, optionally filtered by processing status."""
    stmt = select(Order).order_by(Order.id.desc()).limit(limit)
    if order_status:
        stmt = stmt.where(Order.status == order_status)
    return list(db.scalars(stmt).all())


@app.get("/api/v1/orders/{order_id}", response_model=OrderOut, tags=["orders"])
def get_order(order_id: int, db: Session = Depends(get_db)) -> Order:
    """Fetch a single order by ID."""
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Order {order_id} not found")
    return order


@app.get("/api/v1/worker/status", response_model=list[WorkerStatusOut], tags=["worker"])
def worker_status(db: Session = Depends(get_db)) -> list[WorkerStatusOut]:
    """Return latest heartbeat records for all registered background workers."""
    return build_worker_statuses(db, datetime.now(timezone.utc))
