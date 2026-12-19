"""MongoDB Document Store for parcel scan events."""

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from pymongo import ASCENDING, IndexModel, MongoClient, WriteConcern
from pymongo.errors import BulkWriteError


@dataclass(frozen=True)
class StoredScanDocument:
    """Accepted scan document retrieved from MongoDB."""

    event_id: str
    parcel_id: str
    kind: str
    occurred_at: str
    occurred_at_epoch: int
    device_id: str
    metadata: dict[str, Any]
    batch_id: str
    filename: str
    line_number: int


@dataclass(frozen=True)
class EventIndexEntry:
    """Metadata stored on scan document for deduplication and idempotent retry."""

    origin_line_number: int
    content_hash: bytes
    origin_batch_id: str
    origin_filename: str


def compute_canonical_scan_hash(
    *,
    event_id: str,
    parcel_id: str,
    kind: str,
    occurred_at: str,
    device_id: str,
    metadata: dict[str, Any],
) -> bytes:
    """Compute a deterministic SHA-256 digest ignoring JSON object key order."""
    canonical_obj = {
        "event_id": event_id,
        "parcel_id": parcel_id,
        "kind": kind,
        "occurred_at": occurred_at,
        "device_id": device_id,
        "metadata": metadata,
    }
    payload = json.dumps(
        canonical_obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    return hashlib.sha256(payload).digest()


def _doc_to_stored(raw: dict[str, Any]) -> StoredScanDocument:
    return StoredScanDocument(
        event_id=raw["event_id"],
        parcel_id=raw["parcel_id"],
        kind=raw["kind"],
        occurred_at=raw["occurred_at"],
        occurred_at_epoch=int(raw["occurred_at_epoch"]),
        device_id=raw["device_id"],
        metadata=raw["metadata"],
        batch_id=raw["batch_id"],
        filename=raw["filename"],
        line_number=int(raw["line_number"]),
    )


class NoSQLScanStore:
    """MongoDB-backed document store for scan events and parcel timelines."""

    def __init__(
        self,
        mongodb_uri: str,
        db_name: str,
        collection_name: str,
    ) -> None:
        self.mongodb_uri = mongodb_uri
        self.db_name = db_name
        self.collection_name = collection_name
        self.client: MongoClient[dict[str, Any]] = MongoClient(
            mongodb_uri,
            serverSelectionTimeoutMS=5000,
        )
        self.db = self.client[db_name]
        self.scans = self.db.get_collection(
            collection_name, write_concern=WriteConcern(w=1, j=False)
        )
        self.ensure_indexes()

    def ensure_indexes(self) -> None:
        """Create required MongoDB indexes on the scans collection."""
        self.scans.create_indexes(
            [
                IndexModel(
                    [
                        ("parcel_id", ASCENDING),
                        ("occurred_at_epoch", ASCENDING),
                        ("event_id", ASCENDING),
                    ],
                    name="ix_scans_parcel_timeline",
                )
            ]
        )

    def close(self) -> None:
        """Close the MongoDB client connection pool."""
        self.client.close()

    def _to_mongo_doc(self, doc: StoredScanDocument, content_hash: bytes) -> dict[str, Any]:
        return {
            "_id": doc.event_id,
            "event_id": doc.event_id,
            "parcel_id": doc.parcel_id,
            "kind": doc.kind,
            "occurred_at": doc.occurred_at,
            "occurred_at_epoch": doc.occurred_at_epoch,
            "device_id": doc.device_id,
            "metadata": doc.metadata,
            "content_hash": content_hash,
            "batch_id": doc.batch_id,
            "filename": doc.filename,
            "line_number": doc.line_number,
        }

    def get_event_entries_batch(self, event_ids: list[str]) -> dict[str, EventIndexEntry]:
        """Lookup a chunk of event_ids in one batched $in query."""
        if not event_ids:
            return {}
        cursor = self.scans.find(
            {"_id": {"$in": event_ids}},
            {"content_hash": 1, "batch_id": 1, "filename": 1, "line_number": 1},
        ).batch_size(5000)
        result: dict[str, EventIndexEntry] = {}
        for raw in cursor:
            raw_hash = raw["content_hash"]
            content_hash = (
                bytes(raw_hash)
                if isinstance(raw_hash, (bytes, bytearray, memoryview))
                else bytes.fromhex(raw_hash)
            )
            result[raw["_id"]] = EventIndexEntry(
                origin_line_number=int(raw["line_number"]),
                content_hash=content_hash,
                origin_batch_id=raw["batch_id"],
                origin_filename=raw["filename"],
            )
        return result

    def put_scans_batch(self, items: list[tuple[StoredScanDocument, bytes]]) -> None:
        """Bulk-insert a chunk of accepted scan documents."""
        if not items:
            return
        docs = [self._to_mongo_doc(doc, content_hash) for doc, content_hash in items]
        try:
            self.scans.insert_many(docs, ordered=False, bypass_document_validation=True)
        except BulkWriteError as exc:
            non_dup = [
                err for err in exc.details.get("writeErrors", []) if err.get("code") != 11000
            ]
            if non_dup:
                raise

    def put_scans_optimistic(
        self, items: list[tuple[StoredScanDocument, bytes]]
    ) -> dict[str, EventIndexEntry]:
        """Optimistically insert unique-in-chunk scans; fetch existing metadata only on _id collisions."""
        if not items:
            return {}
        docs = [self._to_mongo_doc(doc, content_hash) for doc, content_hash in items]
        try:
            self.scans.insert_many(docs, ordered=False, bypass_document_validation=True)
            return {}
        except BulkWriteError as exc:
            collided_ids: list[str] = []
            missing_index = False
            for err in exc.details.get("writeErrors", []):
                if err.get("code") != 11000:
                    raise
                idx = err.get("index")
                if isinstance(idx, int) and 0 <= idx < len(docs):
                    collided_ids.append(docs[idx]["_id"])
                else:
                    missing_index = True
            if missing_index:
                return self.get_event_entries_batch([d["_id"] for d in docs])
            return self.get_event_entries_batch(collided_ids)

    def get_parcel_timeline(self, parcel_id: str) -> list[StoredScanDocument]:
        """Fetch all accepted scans for a parcel ordered by (occurred_at_epoch, event_id)."""
        cursor = self.scans.find(
            {"parcel_id": parcel_id},
            {"_id": 0, "content_hash": 0},
        ).sort([("occurred_at_epoch", ASCENDING), ("event_id", ASCENDING)])
        return [_doc_to_stored(raw) for raw in cursor]

    def get_parcel_timelines_batch(
        self, parcel_ids: list[str]
    ) -> dict[str, list[StoredScanDocument]]:
        """Fetch ordered timelines for a slice of parcels in one $in query."""
        results: dict[str, list[StoredScanDocument]] = {pid: [] for pid in parcel_ids}
        if not parcel_ids:
            return results
        cursor = self.scans.find(
            {"parcel_id": {"$in": parcel_ids}},
            {"_id": 0, "content_hash": 0},
        ).batch_size(10000)
        for raw in cursor:
            doc = _doc_to_stored(raw)
            results[doc.parcel_id].append(doc)
        for docs in results.values():
            if len(docs) > 1:
                docs.sort(key=lambda d: (d.occurred_at_epoch, d.event_id))
        return results

    def stats(self) -> dict[str, Any]:
        """Return MongoDB health & collection diagnostics."""
        ping = self.client.admin.command("ping")
        return {
            "backend": "mongodb",
            "database": self.db_name,
            "collection": self.collection_name,
            "ping": ping.get("ok", 0),
        }
