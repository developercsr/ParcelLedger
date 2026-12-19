"""PostgreSQL SQLAlchemy engine, session factory, and bulk query/upsert helpers."""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    ColumnElement,
    Engine,
    String,
    any_,
    bindparam,
    create_engine,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY as PG_ARRAY
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import Base, Shipment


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


def is_postgresql(session: Session) -> bool:
    """Return True when the active SQLAlchemy session is bound to PostgreSQL."""
    bind = session.get_bind()
    return bind is not None and bind.dialect.name == "postgresql"


def set_local_async_commit(session: Session) -> None:
    """Disable WAL fsync wait for the current transaction on PostgreSQL."""
    if is_postgresql(session):
        session.execute(text("SET LOCAL synchronous_commit = off"))


def in_str_filter(
    session: Session, column: Any, values: list[str]
) -> ColumnElement[bool]:
    """Build an indexed string-membership filter optimized for PostgreSQL (= ANY) or SQLite (IN)."""
    if is_postgresql(session):
        return column == any_(bindparam(None, values, type_=PG_ARRAY(String())))  # type: ignore[no-any-return]
    return column.in_(values)  # type: ignore[no-any-return]


def execute_insert_ignore(
    session: Session,
    model: type[Any],
    values: list[dict[str, Any]] | dict[str, Any],
    index_elements: list[str],
) -> None:
    """Execute PostgreSQL INSERT ... ON CONFLICT DO NOTHING."""
    stmt = pg_insert(model).values(values).on_conflict_do_nothing(index_elements=index_elements)
    session.execute(stmt)


def bulk_update_shipments(
    session: Session,
    updates: list[dict[str, Any]],
    updated_at: datetime,
) -> None:
    """Bulk-update derived shipment summaries via UNNEST on PostgreSQL or executemany elsewhere."""
    if not updates:
        return
    if not is_postgresql(session):
        session.execute(update(Shipment), updates)
        return

    session.execute(
        text(
            """
            UPDATE shipments AS s
            SET
                current_status = v.current_status,
                actual_delivered_at = v.actual_delivered_at,
                delivery_event_id = v.delivery_event_id,
                net_credit_paise = v.net_credit_paise,
                updated_at = :updated_at
            FROM unnest(
                CAST(:parcel_ids AS varchar[]),
                CAST(:statuses AS varchar[]),
                CAST(:delivered_ats AS timestamptz[]),
                CAST(:delivery_event_ids AS varchar[]),
                CAST(:net_credits AS integer[])
            ) AS v(
                parcel_id,
                current_status,
                actual_delivered_at,
                delivery_event_id,
                net_credit_paise
            )
            WHERE s.parcel_id = v.parcel_id
            """
        ),
        {
            "updated_at": updated_at,
            "parcel_ids": [row["parcel_id"] for row in updates],
            "statuses": [row["current_status"] for row in updates],
            "delivered_ats": [row["actual_delivered_at"] for row in updates],
            "delivery_event_ids": [row["delivery_event_id"] for row in updates],
            "net_credits": [row["net_credit_paise"] for row in updates],
        },
    )
