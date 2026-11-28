"""Engine and session factory."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from argus.config import Settings


def make_engine(settings: Settings) -> Engine:
    """Create a pooled engine; ``pool_pre_ping`` drops connections the server closed."""
    engine = create_engine(
        settings.database_url.get_secret_value(),
        pool_size=settings.db_pool_size,
        pool_pre_ping=True,
        pool_recycle=1800,
        echo=settings.db_echo,
    )
    if settings.otel_endpoint:
        from argus.monitoring.tracing import instrument_sqlalchemy

        instrument_sqlalchemy(engine)
    return engine


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Session factory; objects stay readable after commit."""
    return sessionmaker(engine, expire_on_commit=False)


@contextmanager
def unit_of_work(factory: sessionmaker[Session]) -> Iterator[Session]:
    """Session scope: commit on success, roll back on any exception."""
    with factory() as session:
        try:
            yield session
            session.commit()
        except BaseException:
            session.rollback()
            raise
