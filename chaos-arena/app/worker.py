"""Background order-processing worker for Chaos Arena.

Polls PostgreSQL using SELECT ... FOR UPDATE SKIP LOCKED, fulfills pending orders,
validates pricing integrity, and maintains a live heartbeat in both PostgreSQL
and a local sentinel file for container healthchecks.
"""

from datetime import datetime, timezone
import logging
from pathlib import Path
import signal
import time

from sqlalchemy import select

from app.config import get_settings
from app.database import SessionLocal
from app.logging_config import configure_logging
from app.models import Order, Product, WorkerHeartbeat
from app.pricing import calculate_order_price
from app.seed import init_db

settings = get_settings()
configure_logging(service_name=settings.service_name, level=settings.log_level)
logger = logging.getLogger("chaos_arena.worker")


class OrderWorker:
    """Stateful background worker with clean SIGTERM shutdown and heartbeat reporting."""

    def __init__(self) -> None:
        self.worker_id = settings.worker_id
        self.running = True
        self.jobs_processed = 0
        self.jobs_failed = 0
        self.last_heartbeat_monotonic = 0.0

    def request_shutdown(self, signum: int, _frame: object) -> None:
        logger.info(
            "Received shutdown signal; draining current work",
            extra={"event": "worker_signal", "signal": signum, "worker_id": self.worker_id},
        )
        self.running = False

    def touch_heartbeat_file(self) -> None:
        """Write current UTC timestamp to local sentinel file for Docker healthcheck."""
        hb_path = Path(settings.worker_heartbeat_file)
        hb_path.parent.mkdir(parents=True, exist_ok=True)
        hb_path.write_text(datetime.now(timezone.utc).isoformat(), encoding="utf-8")

    def upsert_heartbeat(self, status_value: str = "running", current_order_id: int | None = None) -> None:
        """Persist worker liveness and job counters into PostgreSQL."""
        now = datetime.now(timezone.utc)
        with SessionLocal() as db:
            hb = db.get(WorkerHeartbeat, self.worker_id)
            if hb is None:
                hb = WorkerHeartbeat(
                    worker_id=self.worker_id,
                    status=status_value,
                    last_seen_at=now,
                    jobs_processed=self.jobs_processed,
                    jobs_failed=self.jobs_failed,
                    current_order_id=current_order_id,
                )
                db.add(hb)
            else:
                hb.status = status_value
                hb.last_seen_at = now
                hb.jobs_processed = self.jobs_processed
                hb.jobs_failed = self.jobs_failed
                hb.current_order_id = current_order_id
            db.commit()

        self.last_heartbeat_monotonic = time.monotonic()
        if status_value == "running":
            self.touch_heartbeat_file()

    def claim_next_order(self) -> int | None:
        """Atomically claim one pending order using FOR UPDATE SKIP LOCKED."""
        with SessionLocal() as db:
            order = db.scalars(
                select(Order)
                .where(Order.status == "pending")
                .order_by(Order.id.asc())
                .limit(1)
                .with_for_update(skip_locked=True)
            ).first()

            if order is None:
                return None

            order.status = "processing"
            order.updated_at = datetime.now(timezone.utc)
            db.commit()
            return order.id

    def process_order(self, order_id: int) -> None:
        """Validate and complete a claimed order."""
        started = time.perf_counter()
        self.upsert_heartbeat(status_value="running", current_order_id=order_id)

        try:
            with SessionLocal() as db:
                order = db.get(Order, order_id)
                if order is None:
                    raise RuntimeError(f"Claimed order {order_id} disappeared before completion")

                product = db.get(Product, order.product_id)
                if product is None:
                    raise ValueError(f"Referenced product {order.product_id} does not exist")

                expected = calculate_order_price(
                    unit_price_cents=order.unit_price_cents,
                    quantity=order.quantity,
                    bulk_threshold=settings.bulk_discount_threshold,
                    discount_rate=settings.bulk_discount_rate,
                )
                if order.total_cents != expected.total_cents:
                    raise ValueError(
                        f"Pricing integrity mismatch on order {order.id}: "
                        f"stored={order.total_cents}, expected={expected.total_cents}"
                    )

                if settings.worker_processing_delay_seconds > 0:
                    time.sleep(settings.worker_processing_delay_seconds)

                now = datetime.now(timezone.utc)
                order.status = "completed"
                order.error_message = None
                order.processed_at = now
                order.updated_at = now
                db.commit()

            self.jobs_processed += 1
            duration_ms = round((time.perf_counter() - started) * 1000, 2)
            logger.info(
                "Order processed successfully",
                extra={
                    "event": "order_processed",
                    "worker_id": self.worker_id,
                    "order_id": order_id,
                    "duration_ms": duration_ms,
                    "jobs_processed": self.jobs_processed,
                },
            )
        except Exception as exc:
            self.jobs_failed += 1
            logger.error(
                "Order processing failed",
                extra={
                    "event": "order_failed",
                    "worker_id": self.worker_id,
                    "order_id": order_id,
                    "error": str(exc),
                },
            )
            self._mark_order_failed(order_id, str(exc))
        finally:
            try:
                self.upsert_heartbeat(status_value="running", current_order_id=None)
            except Exception as hb_exc:
                logger.warning(
                    "Failed to update heartbeat after processing order",
                    extra={"event": "heartbeat_error", "error": str(hb_exc)},
                )

    def _mark_order_failed(self, order_id: int, error_message: str) -> None:
        try:
            with SessionLocal() as db:
                order = db.get(Order, order_id)
                if order is not None:
                    order.status = "failed"
                    order.error_message = error_message[:500]
                    order.updated_at = datetime.now(timezone.utc)
                    db.commit()
        except Exception as db_exc:
            logger.error(
                "Could not persist failed order state",
                extra={"event": "order_fail_persist_error", "order_id": order_id, "error": str(db_exc)},
            )

    def run_forever(self) -> None:
        """Main worker loop: initialize DB, emit heartbeats, and drain pending orders."""
        logger.info("Starting Chaos Arena background worker", extra={"event": "worker_starting", "worker_id": self.worker_id})
        init_db()
        self.upsert_heartbeat(status_value="running", current_order_id=None)

        while self.running:
            try:
                now_mono = time.monotonic()
                if now_mono - self.last_heartbeat_monotonic >= settings.worker_heartbeat_interval_seconds:
                    self.upsert_heartbeat(status_value="running", current_order_id=None)

                order_id = self.claim_next_order()
                if order_id is not None:
                    self.process_order(order_id)
                else:
                    time.sleep(settings.worker_poll_interval_seconds)
            except Exception as exc:
                logger.error(
                    "Worker loop encountered an error; backing off",
                    extra={"event": "worker_loop_error", "worker_id": self.worker_id, "error": str(exc)},
                )
                time.sleep(max(settings.worker_poll_interval_seconds, 2.0))

        try:
            self.upsert_heartbeat(status_value="stopped", current_order_id=None)
        except Exception as exc:
            logger.warning("Failed to record stopped heartbeat on exit", extra={"event": "shutdown_heartbeat_error", "error": str(exc)})
        logger.info("Chaos Arena background worker stopped cleanly", extra={"event": "worker_stopped", "worker_id": self.worker_id})


def main() -> None:
    worker = OrderWorker()
    signal.signal(signal.SIGINT, worker.request_shutdown)
    signal.signal(signal.SIGTERM, worker.request_shutdown)
    worker.run_forever()


if __name__ == "__main__":
    main()
