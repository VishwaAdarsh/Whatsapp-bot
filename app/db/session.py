"""Database engine and session factory."""

from __future__ import annotations

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker


def normalize_database_url(database_url: str) -> str:
    """Ensure PostgreSQL URLs use the installed psycopg v3 driver."""
    if database_url.startswith("postgres://"):
        return "postgresql+psycopg://" + database_url[len("postgres://") :]
    if database_url.startswith("postgresql://"):
        return "postgresql+psycopg://" + database_url[len("postgresql://") :]
    return database_url


def create_db_engine(database_url: str) -> Engine:
    """Create a SQLAlchemy engine compatible with PostgreSQL/Lakebase and SQLite."""
    normalized_url = normalize_database_url(database_url)
    is_sqlite = normalized_url.startswith("sqlite")
    if is_sqlite:
        connect_args: dict[str, object] = {"check_same_thread": False}
    else:
        connect_args = {
            "connect_timeout": 10,
            "keepalives": 1,
            "keepalives_idle": 30,
            "keepalives_interval": 10,
            "keepalives_count": 5,
        }
    kwargs: dict[str, object] = {
        "connect_args": connect_args,
        "pool_pre_ping": not is_sqlite,
        "future": True,
    }
    if not is_sqlite:
        kwargs["pool_recycle"] = 1800
        kwargs["pool_size"] = 5
        kwargs["max_overflow"] = 5
        kwargs["pool_timeout"] = 15
    return create_engine(normalized_url, **kwargs)


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Create a bound sessionmaker."""
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def check_database_connection(engine: Engine) -> bool:
    """Verify database connectivity with a lightweight SELECT 1."""
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False
