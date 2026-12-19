"""Self-contained pytest fixtures loading fixtures/seed_fixtures.sql and in-memory NoSQL store."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.db.nosql import EventIndexEntry, StoredScanDocument
from app.db.sql import init_sql_schema, make_session_factory
from app.main import create_app

FIXTURES_DIR = Path("fixtures") if Path("fixtures").is_dir() else Path("be/fixtures")


class InMemoryNoSQLScanStore:
    """In-memory implementation of NoSQLScanStore for standalone deterministic testing."""

    def __init__(
        self,
        mongodb_uri: str = "memory://",
        db_name: str = "parcelLedger",
        collection_name: str = "scans",
    ) -> None:
        self.mongodb_uri = mongodb_uri
        self.db_name = db_name
        self.collection_name = collection_name
        self._docs: dict[str, tuple[StoredScanDocument, bytes]] = {}

    def ensure_indexes(self) -> None:
        """No-op index hook matching NoSQLScanStore."""

    def close(self) -> None:
        """No-op close matching NoSQLScanStore."""

    def get_event_entries_batch(self, event_ids: list[str]) -> dict[str, EventIndexEntry]:
        """Look up existing event_ids in one in-memory batch."""
        out: dict[str, EventIndexEntry] = {}
        for eid in event_ids:
            entry = self._docs.get(eid)
            if entry is not None:
                doc, content_hash = entry
                out[eid] = EventIndexEntry(
                    origin_line_number=doc.line_number,
                    content_hash=content_hash,
                    origin_batch_id=doc.batch_id,
                    origin_filename=doc.filename,
                )
        return out

    def put_scans_batch(self, items: list[tuple[StoredScanDocument, bytes]]) -> None:
        """Insert accepted scans idempotently by event_id."""
        for doc, content_hash in items:
            self._docs.setdefault(doc.event_id, (doc, content_hash))

    def put_scans_optimistic(
        self, items: list[tuple[StoredScanDocument, bytes]]
    ) -> dict[str, EventIndexEntry]:
        """Insert non-colliding scans and return existing entries for colliding event_ids."""
        collisions: dict[str, EventIndexEntry] = {}
        for doc, content_hash in items:
            existing = self._docs.get(doc.event_id)
            if existing is None:
                self._docs[doc.event_id] = (doc, content_hash)
            else:
                orig_doc, orig_hash = existing
                collisions[doc.event_id] = EventIndexEntry(
                    origin_line_number=orig_doc.line_number,
                    content_hash=orig_hash,
                    origin_batch_id=orig_doc.batch_id,
                    origin_filename=orig_doc.filename,
                )
        return collisions

    def get_parcel_timeline(self, parcel_id: str) -> list[StoredScanDocument]:
        """Return ordered scan timeline for one parcel."""
        matching = [doc for doc, _ in self._docs.values() if doc.parcel_id == parcel_id]
        matching.sort(key=lambda d: (d.occurred_at_epoch, d.event_id))
        return matching

    def get_parcel_timelines_batch(
        self, parcel_ids: list[str]
    ) -> dict[str, list[StoredScanDocument]]:
        """Return ordered scan timelines for a list of parcel_ids."""
        wanted = set(parcel_ids)
        results: dict[str, list[StoredScanDocument]] = {pid: [] for pid in parcel_ids}
        for doc, _ in self._docs.values():
            if doc.parcel_id in wanted:
                results[doc.parcel_id].append(doc)
        for docs in results.values():
            docs.sort(key=lambda d: (d.occurred_at_epoch, d.event_id))
        return results

    def stats(self) -> dict[str, Any]:
        """Return static store health status."""
        return {
            "backend": "in-memory",
            "database": self.db_name,
            "collection": self.collection_name,
            "ping": 1,
        }


def seed_fixture_merchants_and_shipments(engine: Engine) -> None:
    """Seed fixture merchants and shipments directly from fixtures/seed_fixtures.sql."""
    sql_script = (FIXTURES_DIR / "seed_fixtures.sql").read_text(encoding="utf-8")
    sqlite_script = sql_script.replace("TIMESTAMPTZ ", "")
    raw_conn = engine.raw_connection()
    try:
        raw_conn.executescript(sqlite_script)  # type: ignore[attr-defined]
    finally:
        raw_conn.close()


@pytest.fixture()
def isolated_stores(
    tmp_path: Path,
) -> Iterator[tuple[sessionmaker[Session], InMemoryNoSQLScanStore, Engine]]:
    """Provide standalone SQLite SQL + in-memory NoSQL stores seeded from seed_fixtures.sql."""
    db_file = tmp_path / "pytest_ledger.db"
    engine = create_engine(
        f"sqlite+pysqlite:///{db_file}",
        future=True,
        connect_args={"check_same_thread": False},
    )
    init_sql_schema(engine)
    session_factory = make_session_factory(engine)
    seed_fixture_merchants_and_shipments(engine)

    nosql_store = InMemoryNoSQLScanStore()
    try:
        yield session_factory, nosql_store, engine
    finally:
        nosql_store.close()
        engine.dispose()


@pytest.fixture()
def api_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """Provide an isolated FastAPI TestClient using SQLite and in-memory NoSQL store."""
    monkeypatch.setattr("app.main.NoSQLScanStore", InMemoryNoSQLScanStore)

    db_file = tmp_path / "pytest_api.db"
    upload_dir = tmp_path / "uploads"

    test_settings = Settings(
        host="127.0.0.1",
        port=8000,
        log_level="WARNING",
        sql_database_url=f"sqlite+pysqlite:///{db_file}",
        mongodb_uri="memory://",
        mongodb_db_name="parcelLedger",
        mongodb_collection_name="scans",
        upload_dir=str(upload_dir),
        batch_chunk_size=100,
        enable_embedded_worker=True,
    )
    app = create_app(settings_override=test_settings)
    with TestClient(app) as client:
        seed_fixture_merchants_and_shipments(app.state.engine)
        yield client
