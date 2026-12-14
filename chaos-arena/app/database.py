"""SQLAlchemy 2.0 database engine, session factory, and pool observability helpers."""

from collections.abc import Generator
from typing import Any

from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import QueuePool, StaticPool

from app.config import Settings, get_settings


REQUIRED_TABLES = ("products", "orders", "worker_heartbeats")


class Base(DeclarativeBase):
    """Declarative base for all Chaos Arena ORM models."""


def build_engine(settings: Settings | None = None) -> Engine:
    """Construct a configured SQLAlchemy Engine for PostgreSQL (or SQLite in local tests)."""
    cfg = settings or get_settings()
    url = cfg.database_url

    if url.startswith("sqlite"):
        kwargs: dict[str, Any] = {
            "connect_args": {"check_same_thread": False},
            "future": True,
        }
        if ":memory:" in url:
            kwargs["poolclass"] = StaticPool
        return create_engine(url, **kwargs)

    return create_engine(
        url,
        pool_size=cfg.db_pool_size,
        max_overflow=cfg.db_max_overflow,
        pool_timeout=cfg.db_pool_timeout,
        pool_pre_ping=True,
        connect_args={"connect_timeout": cfg.db_connect_timeout},
        future=True,
    )


engine = build_engine()
SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a scoped database session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def get_pool_stats(target_engine: Engine | None = None) -> dict[str, Any]:
    """Return live SQLAlchemy connection-pool telemetry for /metrics."""
    eng = target_engine or engine
    pool = eng.pool
    if isinstance(pool, QueuePool):
        return {
            "pool_type": "QueuePool",
            "pool_size": pool.size(),
            "checked_in": pool.checkedin(),
            "checked_out": pool.checkedout(),
            "overflow": pool.overflow(),
            "max_overflow": pool._max_overflow,
        }
    return {
        "pool_type": type(pool).__name__,
        "pool_size": 0,
        "checked_in": 0,
        "checked_out": 0,
        "overflow": 0,
        "max_overflow": 0,
    }


def check_database_health(target_engine: Engine | None = None) -> tuple[bool, str]:
    """Verify PostgreSQL connectivity and that all required schema tables exist."""
    eng = target_engine or engine
    try:
        with eng.connect() as conn:
            conn.execute(text("SELECT 1"))
            existing_tables = set(inspect(conn).get_table_names())
        missing = [table for table in REQUIRED_TABLES if table not in existing_tables]
        if missing:
            return False, f"Missing required tables: {', '.join(missing)}"
        return True, "Database reachable and schema verified"
    except Exception as exc:
        return False, f"Database check failed: {exc}"
