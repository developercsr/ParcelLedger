"""Tests for interrupted recovery, JSON/JSONL streaming formats, and merchant report validation."""

import json
import logging
from dataclasses import asdict
from pathlib import Path

import pytest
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
        total_rows=total_rows,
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


def test_multiprocessing_triggered_above_chunk_size(
    isolated_stores: tuple,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Rows <= chunk_size run normally; rows > chunk_size use multiprocessing cleanly."""
    session_factory, nosql_store, _ = isolated_stores
    caplog.set_level(logging.INFO, logger="parcel_ledger.processor")

    # 12 rows > chunk_size=4 -> triggers 3 chunks in multiprocessing.Pool mode
    rows = [
        {
            "event_id": f"EV-MP-{i:02d}",
            "parcel_id": "P-FIX-003",
            "kind": "IN_TRANSIT" if i < 10 else "DELIVERED",
            "occurred_at": f"2026-06-01T{10 + (i % 10):02d}:00:00Z",
            "device_id": "DEV-MP",
            "metadata": {"idx": i},
        }
        for i in range(1, 11)
    ]
    # Add 1 duplicate (within batch) and 1 rejection (unknown parcel) -> total 12 rows
    rows.append(dict(rows[0]))
    rows.append(
        {
            "event_id": "EV-MP-BAD",
            "parcel_id": "P-UNKNOWN-MP",
            "kind": "PICKED_UP",
            "occurred_at": "2026-06-01T10:00:00Z",
            "device_id": "DEV-MP",
            "metadata": {},
        }
    )

    fpath = tmp_path / "mp_events.json"
    fpath.write_text(json.dumps(rows), encoding="utf-8")
    files, manifest_hash, total_rows = resolve_input_manifest(fpath)
    assert total_rows == 12

    with session_factory() as session:
        session.add(
            Batch(
                batch_id="batch-mp",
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
        chunk_size=4,
    )
    res = processor.process_batch("batch-mp")
    assert res.status == "COMPLETED"
    assert res.total_rows == 12
    assert res.accepted_count == 10
    assert res.duplicate_count == 1
    assert res.rejected_count == 1
    assert any("batch_id=batch-mp mode=multiprocessing" in r.message for r in caplog.records)
    caplog.clear()

    # 3 small rows <= chunk_size=4 -> normal single-process path
    small_path = tmp_path / "small_events.json"
    small_path.write_text(json.dumps(rows[:3]), encoding="utf-8")
    s_files, s_hash, s_rows = resolve_input_manifest(small_path)
    with session_factory() as session:
        session.add(
            Batch(
                batch_id="batch-small",
                submission_seq=2,
                input_path=str(small_path),
                manifest_hash=s_hash,
                file_list_json=json.dumps([asdict(f) for f in s_files]),
                status="PENDING",
                total_rows=s_rows,
            )
        )
        session.commit()

    res_small = processor.process_batch("batch-small")
    assert res_small.status == "COMPLETED"
    assert res_small.total_rows == 3
    assert res_small.duplicate_count == 3  # All 3 already ingested by batch-mp
    assert any("batch_id=batch-small mode=normal" in r.message for r in caplog.records)


