"""Idempotent, race-free database schema creation and product catalog seeding."""

import logging
import time

from sqlalchemy import Engine, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.database import Base, engine as default_engine
from app.models import Product

logger = logging.getLogger(__name__)

# Deterministic advisory lock key so simultaneous api + worker startups never race on DDL/seeding
INIT_ADVISORY_LOCK_ID = 424242

DEFAULT_PRODUCTS: list[dict[str, object]] = [
    {"sku": "SKU-WIDGET-01", "name": "Precision Telemetry Widget", "price_cents": 2500, "stock": 100},
    {"sku": "SKU-SENSOR-02", "name": "Thermal Edge Sensor", "price_cents": 4900, "stock": 100},
    {"sku": "SKU-ROUTER-03", "name": "Industrial Mesh Router", "price_cents": 12900, "stock": 50},
    {"sku": "SKU-BATTERY-04", "name": "Redundant UPS Cell Pack", "price_cents": 8500, "stock": 75},
    {"sku": "SKU-RELAY-05", "name": "Solid-State Failover Relay", "price_cents": 3200, "stock": 120},
]


def init_db(target_engine: Engine | None = None, max_attempts: int = 10, retry_delay: float = 1.0) -> None:
    """Create tables and seed default products idempotently with startup retry."""
    eng = target_engine or default_engine
    is_postgres = eng.dialect.name == "postgresql"

    last_error: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            with eng.begin() as conn:
                if is_postgres:
                    # Released automatically when the transaction commits or rolls back
                    conn.execute(
                        text("SELECT pg_advisory_xact_lock(:lock_id)"),
                        {"lock_id": INIT_ADVISORY_LOCK_ID},
                    )

                Base.metadata.create_all(bind=conn)

                if is_postgres:
                    stmt = (
                        pg_insert(Product)
                        .values(DEFAULT_PRODUCTS)
                        .on_conflict_do_nothing(index_elements=["sku"])
                    )
                    conn.execute(stmt)
                else:
                    with Session(bind=conn) as session:
                        existing_skus = set(session.scalars(select(Product.sku)).all())
                        for item in DEFAULT_PRODUCTS:
                            if item["sku"] not in existing_skus:
                                session.add(Product(**item))
                        session.flush()

            logger.info(
                "Database schema initialized and default catalog verified",
                extra={"event": "db_initialized", "dialect": eng.dialect.name, "attempt": attempt},
            )
            return
        except Exception as exc:
            last_error = exc
            logger.warning(
                "Database initialization attempt failed; retrying",
                extra={"event": "db_init_retry", "attempt": attempt, "max_attempts": max_attempts, "error": str(exc)},
            )
            if attempt < max_attempts:
                time.sleep(retry_delay)

    raise RuntimeError(f"Failed to initialize database after {max_attempts} attempts") from last_error
