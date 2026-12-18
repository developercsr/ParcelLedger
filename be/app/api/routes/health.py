"""Health check endpoint verifying SQL and NoSQL stores."""

from fastapi import APIRouter, Depends, Request
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.deps import get_db_session, get_nosql_store
from app.db.nosql import NoSQLScanStore

router = APIRouter(tags=["health"])


@router.get("/health")
def health_check(
    request: Request,
    session: Session = Depends(get_db_session),
    nosql_store: NoSQLScanStore = Depends(get_nosql_store),
) -> dict:
    """Verify relational SQL and NoSQL store readiness."""
    session.execute(text("SELECT 1"))
    return {
        "status": "ok",
        "sql": "connected",
        "nosql": nosql_store.stats(),
        "embedded_worker_enabled": bool(request.app.state.settings.enable_embedded_worker),
    }
