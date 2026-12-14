"""Dedicated Live Status Dashboard server for Chaos Arena.

Runs as its own container so the UI remains online and turns RED/AMBER
even when the target API, PostgreSQL database, or background worker fails.
"""

import asyncio
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import sys
import time
from typing import Any

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
import httpx
from pydantic import BaseModel, Field

API_BASE_URL = os.getenv("API_BASE_URL", "http://api:8000").rstrip("/")
POLL_TIMEOUT_SECONDS = float(os.getenv("DASHBOARD_POLL_TIMEOUT_SECONDS", "2.5"))
STATIC_DIR = Path(__file__).resolve().parent / "static"
_STARTED_AT = time.monotonic()


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return json.dumps(
            {
                "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
                "level": record.levelname,
                "service": "dashboard",
                "message": record.getMessage(),
            }
        )


def _configure_logging() -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(_JsonFormatter())
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(os.getenv("LOG_LEVEL", "INFO").upper())
    logging.getLogger("uvicorn.access").disabled = True


_configure_logging()
logger = logging.getLogger("chaos_arena.dashboard")

app = FastAPI(title="Chaos Arena — Live Status Dashboard", version="0.1.0")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


class TestOrderPayload(BaseModel):
    product_id: int = Field(default=1, gt=0)
    quantity: int = Field(default=1, gt=0, le=100)


async def _fetch_json(client: httpx.AsyncClient, path: str) -> dict[str, Any]:
    url = f"{API_BASE_URL}{path}"
    started = time.perf_counter()
    try:
        resp = await client.get(url, headers={"X-Chaos-Dashboard": "1"})
        latency_ms = round((time.perf_counter() - started) * 1000, 1)
        try:
            body = resp.json()
        except Exception:
            body = {"raw": resp.text[:300]}
        return {
            "ok": resp.status_code < 400,
            "reachable": True,
            "status_code": resp.status_code,
            "latency_ms": latency_ms,
            "data": body,
            "error": None if resp.status_code < 400 else f"HTTP {resp.status_code}",
        }
    except Exception as exc:
        latency_ms = round((time.perf_counter() - started) * 1000, 1)
        return {
            "ok": False,
            "reachable": False,
            "status_code": None,
            "latency_ms": latency_ms,
            "data": None,
            "error": str(exc),
        }


@app.get("/", include_in_schema=False)
def serve_index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/health")
def dashboard_health() -> dict[str, Any]:
    return {
        "status": "ok",
        "service": "dashboard",
        "api_target": API_BASE_URL,
        "uptime_seconds": round(time.monotonic() - _STARTED_AT, 2),
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/api/status")
async def aggregated_status() -> dict[str, Any]:
    """Poll target API probes and operational data in parallel for live UI rendering."""
    timeout = httpx.Timeout(POLL_TIMEOUT_SECONDS)
    async with httpx.AsyncClient(timeout=timeout) as client:
        health_res, ready_res, metrics_res, products_res, orders_res = await asyncio.gather(
            _fetch_json(client, "/health"),
            _fetch_json(client, "/ready"),
            _fetch_json(client, "/metrics"),
            _fetch_json(client, "/api/v1/products"),
            _fetch_json(client, "/api/v1/orders?limit=15"),
        )

    api_ok = health_res["ok"]
    ready_data = ready_res["data"] if isinstance(ready_res["data"], dict) else {}
    ready_checks = ready_data.get("checks", {}) if isinstance(ready_data.get("checks"), dict) else {}
    metrics_data = metrics_res["data"] if isinstance(metrics_res["data"], dict) else {}

    db_check = ready_checks.get("database", {})
    worker_check = ready_checks.get("worker", {})

    db_ok = db_check.get("status") == "ok"
    worker_ok = worker_check.get("status") == "ok"

    orders_block = metrics_data.get("orders", {}) if isinstance(metrics_data, dict) else {}
    order_counts = orders_block.get("counts", {"pending": 0, "processing": 0, "completed": 0, "failed": 0})
    oldest_pending = orders_block.get("oldest_pending_age_seconds")
    failed_orders = int(order_counts.get("failed", 0) or 0)

    if not api_ok or not db_ok:
        pipeline_status = "down"
        pipeline_detail = "Pipeline unavailable because API or database is down"
    elif not worker_ok:
        pipeline_status = "degraded"
        pipeline_detail = "Orders are queueing because no healthy worker heartbeat is active"
    elif oldest_pending is not None and oldest_pending > 15:
        pipeline_status = "degraded"
        pipeline_detail = f"Pending order backlog detected (oldest pending {oldest_pending:.1f}s)"
    elif failed_orders > 0:
        pipeline_status = "degraded"
        pipeline_detail = f"{failed_orders} failed order(s) recorded"
    else:
        pipeline_status = "ok"
        pipeline_detail = "Order ingestion and background fulfillment nominal"

    if not api_ok or not db_ok:
        overall_status = "outage"
    elif not ready_res["ok"] or not worker_ok or pipeline_status != "ok":
        overall_status = "degraded"
    else:
        overall_status = "operational"

    return {
        "overall_status": overall_status,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "api_target": API_BASE_URL,
        "components": {
            "api": {
                "status": "ok" if api_ok else "down",
                "http_status": health_res["status_code"],
                "latency_ms": health_res["latency_ms"],
                "uptime_seconds": (health_res["data"] or {}).get("uptime_seconds")
                if isinstance(health_res["data"], dict)
                else None,
                "detail": "Liveness probe responding 200 OK"
                if api_ok
                else f"API unreachable or unhealthy ({health_res['error']})",
            },
            "database": {
                "status": "ok" if db_ok else ("down" if not api_ok or db_check.get("status") == "fail" else "unknown"),
                "detail": db_check.get("detail")
                or ("Cannot query database while API is down" if not api_ok else "Readiness probe did not return DB status"),
                "pool": metrics_data.get("database_pool", {}) if isinstance(metrics_data, dict) else {},
            },
            "worker": {
                "status": "ok" if worker_ok else ("down" if api_ok else "unknown"),
                "detail": worker_check.get("detail")
                or ("Cannot query worker status while API is down" if not api_ok else "No worker telemetry available"),
                "workers": metrics_data.get("workers", []) if isinstance(metrics_data, dict) else [],
            },
            "pipeline": {
                "status": pipeline_status,
                "detail": pipeline_detail,
                "counts": order_counts,
                "total": orders_block.get("total", 0),
                "oldest_pending_age_seconds": oldest_pending,
            },
        },
        "http_metrics": metrics_data.get("http", {}) if isinstance(metrics_data, dict) else {},
        "products": products_res["data"] if products_res["ok"] and isinstance(products_res["data"], list) else [],
        "recent_orders": orders_res["data"] if orders_res["ok"] and isinstance(orders_res["data"], list) else [],
    }


@app.post("/api/test-order")
async def create_test_order(payload: TestOrderPayload) -> JSONResponse:
    """Proxy a live order submission to the target API for quick verification and demos."""
    timeout = httpx.Timeout(POLL_TIMEOUT_SECONDS)
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(
                f"{API_BASE_URL}/api/v1/orders",
                json=payload.model_dump(),
            )
        try:
            body = resp.json()
        except Exception:
            body = {"detail": resp.text[:300]}
        return JSONResponse(status_code=resp.status_code, content=body)
    except Exception as exc:
        logger.warning("Failed to submit test order to API: %s", exc)
        return JSONResponse(
            status_code=503,
            content={"detail": f"Could not reach target API: {exc}"},
        )
