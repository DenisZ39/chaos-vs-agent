"""Pydantic v2 request and response schemas for Chaos Arena HTTP endpoints."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ProductOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    sku: str
    name: str
    price_cents: int
    stock: int
    updated_at: datetime


class ProductRestockRequest(BaseModel):
    delta: int = Field(..., gt=0, le=10000, description="Number of units to add to stock")


class OrderCreateRequest(BaseModel):
    product_id: int = Field(..., gt=0)
    quantity: int = Field(..., gt=0, le=1000)


class OrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    product_id: int
    quantity: int
    unit_price_cents: int
    discount_cents: int
    total_cents: int
    status: str
    error_message: str | None = None
    created_at: datetime
    updated_at: datetime
    processed_at: datetime | None = None


class WorkerStatusOut(BaseModel):
    worker_id: str
    status: str
    last_seen_at: datetime
    heartbeat_age_seconds: float
    is_fresh: bool
    jobs_processed: int
    jobs_failed: int
    current_order_id: int | None = None


class HealthResponse(BaseModel):
    status: str
    service: str
    uptime_seconds: float
    timestamp: datetime


class ComponentCheck(BaseModel):
    status: str
    detail: str


class ReadyResponse(BaseModel):
    status: str
    service: str
    checks: dict[str, ComponentCheck]
    timestamp: datetime


class MetricsResponse(BaseModel):
    service: str
    uptime_seconds: float
    http: dict[str, Any]
    database_pool: dict[str, Any]
    orders: dict[str, Any]
    workers: list[WorkerStatusOut]
    timestamp: datetime
