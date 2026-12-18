"""PostgreSQL SQLAlchemy engine, session factory, and upserts."""

from typing import Any

from sqlalchemy import Engine, create_engine
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import Base


def build_sql_engine(database_url: str) -> Engine:
    """Create a pooled PostgreSQL SQLAlchemy engine."""
    return create_engine(
        database_url,
        future=True,
        pool_pre_ping=True,
        pool_size=10,
        max_overflow=20,
    )


def init_sql_schema(engine: Engine) -> None:
    """Create all SQL tables and indexes if they do not exist."""
    Base.metadata.create_all(bind=engine)


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Build a SQLAlchemy sessionmaker bound to the engine."""
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def execute_insert_ignore(
    session: Session,
    model: type[Any],
    values: list[dict[str, Any]] | dict[str, Any],
    index_elements: list[str],
) -> None:
    """Execute PostgreSQL INSERT ... ON CONFLICT DO NOTHING."""
    stmt = pg_insert(model).values(values).on_conflict_do_nothing(index_elements=index_elements)
    session.execute(stmt)
