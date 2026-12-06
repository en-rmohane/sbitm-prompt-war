from collections.abc import Generator
from contextlib import contextmanager

from flask import g
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import NullPool

from app.config import Config


class Base(DeclarativeBase):
    """SQLAlchemy 2.x declarative base for all Prompt War models."""
    pass


def build_engine(database_url: str | None = None) -> Engine:
    """
    Create a serverless-safe SQLAlchemy 2.x Engine.

    NullPool reasoning:
    Vercel serverless functions scale horizontally across isolated containers.
    Keeping persistent client-side connection pools (QueuePool) in each lambda
    causes connection exhaustion on Neon/Supabase free tiers when 200 students
    hit endpoints concurrently. With `poolclass=NullPool`, SQLAlchemy acquires a
    short-lived connection from the external PgBouncer `-pooler` endpoint and
    closes it immediately when the request finishes.
    """
    url = (database_url or Config.DATABASE_URL).strip()
    if not url:
        raise RuntimeError(
            "DATABASE_URL is not configured. Provide a pooled PostgreSQL URL "
            "(e.g. Neon '-pooler' host)."
        )
    if url.startswith("sqlite"):
        raise RuntimeError("SQLite is prohibited in Prompt War.")

    return create_engine(
        url,
        poolclass=NullPool,
        pool_pre_ping=True,
        connect_args={"connect_timeout": Config.DB_CONNECT_TIMEOUT},
        future=True,
    )


_engine: Engine | None = None
_SessionLocal: sessionmaker[Session] | None = None


def get_engine() -> Engine:
    global _engine
    if _engine is None:
        _engine = build_engine()
    return _engine


def get_session_factory() -> sessionmaker[Session]:
    global _SessionLocal
    if _SessionLocal is None:
        factory = sessionmaker(
            bind=get_engine(),
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
            class_=Session,
        )

        # Enforce a 10s statement_timeout per transaction. Using SET LOCAL inside
        # after_begin works reliably with PgBouncer transaction-pooling (-pooler).
        @event.listens_for(factory, "after_begin")
        def _set_statement_timeout(session: Session, transaction, connection) -> None:
            if connection.dialect.name == "postgresql":
                timeout_ms = int(Config.DB_STATEMENT_TIMEOUT_MS)
                connection.execute(text(f"SET LOCAL statement_timeout = {timeout_ms}"))

        _SessionLocal = factory
    return _SessionLocal


def reset_db_globals() -> None:
    """Reset cached engine/sessionmaker (useful in test suites)."""
    global _engine, _SessionLocal
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _SessionLocal = None


def get_db() -> Session:
    """Return a request-scoped SQLAlchemy session stored on Flask `g`."""
    if "db_session" not in g:
        g.db_session = get_session_factory()()
    return g.db_session


def close_db(exception: BaseException | None = None) -> None:
    """Teardown hook: close request-scoped session and return connection immediately."""
    db: Session | None = g.pop("db_session", None)
    if db is not None:
        if exception is not None:
            db.rollback()
        db.close()


@contextmanager
def session_scope() -> Generator[Session, None, None]:
    """Standalone context manager for CLI scripts like seed_admin.py."""
    session = get_session_factory()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def init_db() -> None:
    """Create all tables and indexes idempotently (called by seed_admin.py)."""
    import app.models  # noqa: F401 - ensures all models are registered on Base.metadata
    Base.metadata.create_all(bind=get_engine())
