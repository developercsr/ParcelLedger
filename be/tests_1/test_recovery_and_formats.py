"""Tests for interrupted recovery, JSON/JSONL streaming formats, and merchant report validation."""

import json
from dataclasses import asdict
from pathlib import Path

from fastapi.testclient import TestClient

from app.db.models import Batch
from app.services.processor import BatchProcessor
from app.services.validation import resolve_input_manifest


def test_interrupted_after_scans_stored_recovers_on_retry(
    isolated_stores: tuple,
    tmp_path: Path,
) -> None:
    """Simulate a failure after NoSQL writes and confirm retry completes credits cleanly."""
    session_factory, nosql_store, _ = isolated_stores
    fpath = tmp_path / "recover.json"
    fpath.write_text(
        json.dumps(
            [
                {
                    "event_id": "EV-REC-01",
                    "parcel_id": "P-FIX-003",
                    "kind": "DELIVERED",
                    "occurred_at": "2026-06-01T15:00:00Z",
                    "device_id": "DEV-REC",
                    "metadata": {"test": "recovery"},
                }
            ]
        ),
        encoding="utf-8",
    )

    files, manifest_hash, total_rows = resolve_input_manifest(fpath)
    with session_factory() as session:
        session.add(
            Batch(
                batch_id="batch-recover",
                submission_seq=1,
                input_path=str(fpath),
                manifest_hash=manifest_hash,
                file_list_json=json.dumps([asdict(f) for f in files]),
                status="PENDING",
                total_rows=total_rows,
            )
        )
        session.commit()

    processor = BatchProcessor(
        session_factory=session_factory,
        nosql_store=nosql_store,
        chunk_size=10,
    )
    # Stage 1: ingest scans to MongoDB and mark FAILED before credit reconciliation
    processor._ingest_files(
        batch_id="batch-recover",
        files=files,
        resume_file_idx=0,
        resume_line=0,
    )
    with session_factory() as session:
        b = session.get(Batch, "batch-recover")
        assert b is not None
        b.status = "FAILED"
        b.error_message = "Simulated crash after NoSQL writes"
        session.commit()

    # Retry from FAILED checkpoint should reconcile credits cleanly without re-ingesting
    res = processor.process_batch("batch-recover")
    assert res.status == "COMPLETED"
    assert res.accepted_count == 1
    assert res.duplicate_count == 0
    assert res.rejected_count == 0

    with session_factory() as session:
        from app.db.models import Shipment

        sh = session.get(Shipment, "P-FIX-003")
        assert sh is not None
        assert sh.current_status == "DELIVERED"
        assert sh.net_credit_paise == 1000  # 10% of 10000


def test_jsonl_upload_and_invalid_extension_rejected(api_client: TestClient) -> None:
    """Confirm .jsonl lines upload & process properly while unsupported extensions return 400."""
    jsonl_content = (
        b'{"event_id":"EV-JL-1","parcel_id":"P-FIX-003","kind":"DELIVERED",'
        b'"occurred_at":"2026-06-01T14:00:00Z","device_id":"DEV-1","metadata":{"k":"v"}}\n'
        b"{not valid json}\n"
    )

    ok = api_client.post(
        "/api/v1/batches/upload",
        files=[("files", ("events.jsonl", jsonl_content, "application/x-ndjson"))],
        data={"batch_id": "jl-batch"},
    )
    assert ok.status_code == 200
    body = ok.json()
    assert body["total_rows"] == 2
    assert body["accepted_count"] == 1
    assert body["rejected_count"] == 1
    assert body["rejection_breakdown"] == {"malformed_json": 1}

    bad = api_client.post(
        "/api/v1/batches/upload",
        files=[("files", ("bad.txt", b"{}", "text/plain"))],
    )
    assert bad.status_code == 400


def test_merchant_report_requires_valid_merchant_id(api_client: TestClient) -> None:
    """Confirm Merchant Report rejects omitted, blank, or unknown merchant_id."""
    assert api_client.get("/api/v1/merchants/report").status_code == 422
    assert api_client.get("/api/v1/merchants/report?merchant_id=%20%20").status_code == 400
    assert api_client.get("/api/v1/merchants/report?merchant_id=M-DOES-NOT-EXIST").status_code == 404


def test_multi_file_upload_processes_all_files_in_order(api_client: TestClient) -> None:
    """Uploading multiple JSON/JSONL files in one batch processes every file deterministically."""
    file_b = (
        b'[{"event_id":"EV-MF-1","parcel_id":"P-FIX-003","kind":"DELIVERED",'
        b'"occurred_at":"2026-06-01T14:00:00Z","device_id":"DEV-2","metadata":{"src":"b"}}]'
    )
    file_a = (
        b'{"event_id":"EV-MF-1","parcel_id":"P-FIX-003","kind":"DELIVERED",'
        b'"occurred_at":"2026-06-01T14:00:00Z","device_id":"DEV-1","metadata":{"src":"a"}}\n'
    )
    # Intentionally pass b.json before a.jsonl; alphabetical order puts a.jsonl first (EV-MF-1 wins)
    resp = api_client.post(
        "/api/v1/batches/upload",
        files=[
            ("files", ("b.json", file_b, "application/json")),
            ("files", ("a.jsonl", file_a, "application/x-ndjson")),
        ],
        data={"batch_id": "multi-file-batch"},
    )
    assert resp.status_code == 200
    data = resp.json()
    # Result: 2 total rows (1 from a.jsonl + 1 from b.json), 1 accepted, 1 rejected (conflicting_event_id from b.json)
    assert data["total_rows"] == 2
    assert data["accepted_count"] == 1
    assert data["rejected_count"] == 1
    assert data["rejection_breakdown"] == {"conflicting_event_id": 1}

    parcel = api_client.get("/api/v1/parcels/P-FIX-003").json()
    assert parcel["timeline"][0]["filename"] == "a.jsonl"
    assert parcel["timeline"][0]["device_id"] == "DEV-1"

