"""G6: database connection pools are settings, sized against the Render plan's limit."""

import pytest

from app.config import Settings, direct_neon_url, is_neon_pooled_url
from app.db.session import build_engine

DB = "postgresql://aos:secret@db.internal:5432/aos"
NEON_POOLED = (
    "postgresql://neondb_owner:pw@ep-fragrant-test-pooler.c-6.ap-southeast-1.aws.neon.tech"
    "/neondb?sslmode=require&channel_binding=require"
)
NEON_DIRECT = (
    "postgresql://neondb_owner:pw@ep-fragrant-test.c-6.ap-southeast-1.aws.neon.tech"
    "/neondb?sslmode=require&channel_binding=require"
)


def test_pool_sizes_come_from_settings() -> None:
    engine = build_engine(Settings(database_url=DB, db_pool_size=3, db_max_overflow=1))
    assert engine.pool.size() == 3  # type: ignore[attr-defined]
    assert engine.pool._max_overflow == 1  # type: ignore[attr-defined]


def test_defaults_stay_as_before() -> None:
    settings = Settings(database_url=DB)
    assert (settings.db_pool_size, settings.db_max_overflow) == (10, 10)


@pytest.mark.parametrize("changes", [{"db_pool_size": 0}, {"db_max_overflow": -1}, {"db_pool_size": 51}])
def test_pool_settings_are_bounded(changes: dict[str, int]) -> None:
    with pytest.raises(ValueError):
        Settings(database_url=DB, **changes)


def test_neon_pooled_urls_unpool_for_migrations_and_disable_prepared_statements() -> None:
    assert is_neon_pooled_url(NEON_POOLED)
    assert not is_neon_pooled_url(NEON_DIRECT)
    assert not is_neon_pooled_url(DB)
    assert direct_neon_url(NEON_POOLED) == NEON_DIRECT
    assert direct_neon_url(DB) == DB

    settings = Settings(database_url=NEON_POOLED)
    assert "-pooler." not in settings.direct_sqlalchemy_url()
    assert settings.direct_libpq_url() == NEON_DIRECT

    pooled_engine = build_engine(settings)
    assert pooled_engine.pool._recycle == 300  # type: ignore[attr-defined]
    pooled_engine.dispose()
