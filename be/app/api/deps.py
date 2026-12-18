"""Shared FastAPI dependencies accessing app state."""

from collections.abc import Generator

from fastapi import Request
from sqlalchemy.orm import Session

from app.db.nosql import NoSQLScanStore
from app.worker.runner import BatchWorker


def get_db_session(request: Request) -> Generator[Session]:
    """Yield a SQLAlchemy session from app state."""
    session = request.app.state.session_factory()
    try:
        yield session
    finally:
        session.close()


def get_nosql_store(request: Request) -> NoSQLScanStore:
    """Return the shared NoSQL scan document store."""
    return request.app.state.nosql_store


def get_batch_worker(request: Request) -> BatchWorker:
    """Return the background batch worker."""
    return request.app.state.worker
