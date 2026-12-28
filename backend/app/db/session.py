from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings, get_settings, is_neon_pooled_url


@lru_cache
def get_engine() -> Engine:
    return build_engine(get_settings())


def build_engine(settings: Settings) -> Engine:
    """One pool per process (API, worker). Size it with AOS_DB_POOL_SIZE / AOS_DB_MAX_OVERFLOW
    against the database plan's connection limit (docs/operations/deploy-render.md)."""
    url = settings.sqlalchemy_url()
    connect_args: dict[str, object] = {
        "application_name": "aos-api",
        "connect_timeout": settings.db_connect_timeout_seconds,
    }
    if is_neon_pooled_url(url):
        # Neon's `-pooler` endpoints run PgBouncer transaction pooling, which requires disabling
        # server-side prepared statements in psycopg 3.
        connect_args["prepare_threshold"] = 0
    return create_engine(
        url,
        pool_pre_ping=True,
        pool_recycle=300,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        connect_args=connect_args,
    )


@lru_cache
def get_sessionmaker() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), expire_on_commit=False, autoflush=False)


def get_db() -> Iterator[Session]:
    """FastAPI dependency: one session per request. Services commit explicitly."""
    with get_sessionmaker()() as session:
        yield session
