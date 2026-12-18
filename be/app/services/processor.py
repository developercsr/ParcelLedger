"""Bounded-chunk batch processor with timing logs and crash-safe recovery."""

import json
import logging
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import (
    Batch,
    BatchAffectedParcel,
    BatchRejection,
    CreditLedger,
    Shipment,
    utc_now,
)
from app.db.nosql import EventIndexEntry, NoSQLScanStore, StoredScanDocument
from app.db.sql import execute_insert_ignore
from app.services.credits import reconstruct_parcel_state
from app.services.validation import (
    InputFileSpec,
    ParsedScan,
    RejectionRecord,
    is_json_array_file,
    iter_json_array_items,
    validate_parsed_obj,
    validate_raw_line,
)

logger = logging.getLogger("parcel_ledger.processor")

SQL_IN_BATCH_SIZE = 5000
WORKER_ADVISORY_LOCK_KEY = 987654321


class BatchInterruptedError(RuntimeError):
    """Raised when batch processing stops cleanly due to server shutdown."""


@dataclass(frozen=True)
class BatchProcessResult:
    """Summary returned after processing a batch."""

    batch_id: str
    status: str
    total_rows: int
    processed_rows: int
    accepted_count: int
    duplicate_count: int
    rejected_count: int
    elapsed_seconds: float


def _chunked(items: list[str], size: int) -> Iterable[list[str]]:
    for i in range(0, len(items), size):
        yield items[i : i + size]


class BatchProcessor:
    """Executes batch scan ingestion into MongoDB and credit ledger reconciliation in PostgreSQL."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        nosql_store: NoSQLScanStore,
        chunk_size: int = 5000,
    ) -> None:
        self.session_factory = session_factory
        self.nosql_store = nosql_store
        self.chunk_size = chunk_size

    @contextmanager
    def _worker_db_lock(
        self, should_stop: Callable[[], bool] | None = None
    ) -> Iterator[None]:
        """Serialize batch execution across processes using a PostgreSQL advisory lock."""
        engine = self.session_factory.kw.get("bind")
        if engine is not None and engine.dialect.name == "postgresql":
            with engine.connect() as lock_conn:
                lock_conn = lock_conn.execution_options(isolation_level="AUTOCOMMIT")
                while True:
                    if should_stop is not None and should_stop():
                        raise BatchInterruptedError("Interrupted while waiting for worker lock")
                    acquired = lock_conn.execute(
                        text("SELECT pg_try_advisory_lock(:key)"),
                        {"key": WORKER_ADVISORY_LOCK_KEY},
                    ).scalar()
                    if acquired:
                        break
                    time.sleep(0.1)
                try:
                    yield
                finally:
                    lock_conn.execute(
                        text("SELECT pg_advisory_unlock(:key)"),
                        {"key": WORKER_ADVISORY_LOCK_KEY},
                    )
        else:
            yield

    def process_batch(
        self,
        batch_id: str,
        *,
        should_stop: Callable[[], bool] | None = None,
    ) -> BatchProcessResult:
        """Process or resume a batch job until completion, interruption, or failure."""
        with self._worker_db_lock(should_stop=should_stop):
            return self._process_batch_locked(batch_id, should_stop=should_stop)

    def _process_batch_locked(
        self,
        batch_id: str,
        *,
        should_stop: Callable[[], bool] | None = None,
    ) -> BatchProcessResult:
        start_perf = time.perf_counter()

        with self.session_factory() as session:
            batch = session.get(Batch, batch_id)
            if batch is None:
                raise KeyError(f"Batch not found: {batch_id}")

            if batch.status == "COMPLETED":
                return BatchProcessResult(
                    batch_id=batch.batch_id,
                    status=batch.status,
                    total_rows=batch.total_rows,
                    processed_rows=batch.processed_rows,
                    accepted_count=batch.accepted_count,
                    duplicate_count=batch.duplicate_count,
                    rejected_count=batch.rejected_count,
                    elapsed_seconds=batch.elapsed_seconds or 0.0,
                )

            files = [InputFileSpec(**f) for f in json.loads(batch.file_list_json)]
            resume_file_idx = batch.last_completed_file_idx
            resume_line = batch.last_completed_line
            total_rows = batch.total_rows

            if batch.started_at is None:
                batch.started_at = utc_now()
            if batch.status != "SCANS_STORED":
                batch.status = "RUNNING"
            batch.error_message = None
            session.commit()

        logger.info(
            "batch_start batch_id=%s files=%d total_rows=%d resume_file=%d resume_line=%d",
            batch_id,
            len(files),
            total_rows,
            resume_file_idx,
            resume_line,
        )

        try:
            ingest_seconds = 0.0
            if resume_file_idx < len(files):
                t_ingest = time.perf_counter()
                self._ingest_files(
                    batch_id=batch_id,
                    files=files,
                    resume_file_idx=resume_file_idx,
                    resume_line=resume_line,
                    should_stop=should_stop,
                )
                ingest_seconds = time.perf_counter() - t_ingest

                with self.session_factory() as session:
                    batch = session.get(Batch, batch_id)
                    assert batch is not None
                    batch.status = "SCANS_STORED"
                    session.commit()

            t_reconcile = time.perf_counter()
            affected_count = self._reconcile_credits(
                batch_id=batch_id, should_stop=should_stop
            )
            reconcile_seconds = time.perf_counter() - t_reconcile

            elapsed = round(time.perf_counter() - start_perf, 6)
            with self.session_factory() as session:
                batch = session.get(Batch, batch_id)
                assert batch is not None
                batch.status = "COMPLETED"
                batch.completed_at = utc_now()
                batch.elapsed_seconds = (batch.elapsed_seconds or 0.0) + elapsed
                batch.error_message = None
                session.commit()

                rate = round(batch.processed_rows / elapsed, 2) if elapsed > 0 else 0.0
                logger.info(
                    "batch_complete batch_id=%s rows=%d accepted=%d duplicate=%d "
                    "rejected=%d affected_parcels=%d ingest_s=%.4f reconcile_s=%.4f "
                    "total_s=%.4f rows_per_s=%.2f",
                    batch.batch_id,
                    batch.processed_rows,
                    batch.accepted_count,
                    batch.duplicate_count,
                    batch.rejected_count,
                    affected_count,
                    ingest_seconds,
                    reconcile_seconds,
                    elapsed,
                    rate,
                )

                return BatchProcessResult(
                    batch_id=batch.batch_id,
                    status=batch.status,
                    total_rows=batch.total_rows,
                    processed_rows=batch.processed_rows,
                    accepted_count=batch.accepted_count,
                    duplicate_count=batch.duplicate_count,
                    rejected_count=batch.rejected_count,
                    elapsed_seconds=batch.elapsed_seconds,
                )
        except BatchInterruptedError:
            elapsed = round(time.perf_counter() - start_perf, 6)
            logger.info("batch_interrupted batch_id=%s elapsed_s=%.4f", batch_id, elapsed)
            raise
        except Exception as exc:
            elapsed = round(time.perf_counter() - start_perf, 6)
            logger.exception("batch_failed batch_id=%s elapsed_s=%.4f", batch_id, elapsed)
            with self.session_factory() as session:
                batch = session.get(Batch, batch_id)
                if batch is not None and batch.status != "COMPLETED":
                    batch.status = "FAILED"
                    batch.error_message = str(exc)
                    session.commit()
            raise

    def _ingest_files(
        self,
        *,
        batch_id: str,
        files: list[InputFileSpec],
        resume_file_idx: int,
        resume_line: int,
        should_stop: Callable[[], bool] | None = None,
    ) -> None:
        for file_idx in range(resume_file_idx, len(files)):
            if should_stop is not None and should_stop():
                raise BatchInterruptedError("Interrupted during file ingestion")
            spec = files[file_idx]
            min_line = resume_line if file_idx == resume_file_idx else 0
            chunk_items: list[tuple[int, Any, bool]] = []
            last_line_seen = min_line

            if is_json_array_file(spec.abs_path):
                for item_num, obj in iter_json_array_items(spec.abs_path, start_index=min_line):
                    last_line_seen = item_num
                    chunk_items.append((item_num, obj, True))
                    if len(chunk_items) >= self.chunk_size:
                        self._process_chunk(
                            batch_id=batch_id,
                            filename=spec.rel_name,
                            chunk_items=chunk_items,
                            next_file_idx=file_idx,
                            checkpoint_line=item_num,
                        )
                        chunk_items.clear()
                        if should_stop is not None and should_stop():
                            raise BatchInterruptedError("Interrupted during JSON array chunk ingestion")
            else:
                with open(spec.abs_path, encoding="utf-8") as fh:
                    for line_number, raw_line in enumerate(fh, start=1):
                        if line_number <= min_line:
                            continue
                        last_line_seen = line_number
                        chunk_items.append((line_number, raw_line, False))
                        if len(chunk_items) >= self.chunk_size:
                            self._process_chunk(
                                batch_id=batch_id,
                                filename=spec.rel_name,
                                chunk_items=chunk_items,
                                next_file_idx=file_idx,
                                checkpoint_line=line_number,
                            )
                            chunk_items.clear()
                            if should_stop is not None and should_stop():
                                raise BatchInterruptedError("Interrupted during JSONL chunk ingestion")

            if chunk_items:
                self._process_chunk(
                    batch_id=batch_id,
                    filename=spec.rel_name,
                    chunk_items=chunk_items,
                    next_file_idx=file_idx + 1,
                    checkpoint_line=0,
                )
            elif last_line_seen > min_line or file_idx >= resume_file_idx:
                with self.session_factory() as session:
                    batch = session.get(Batch, batch_id)
                    assert batch is not None
                    batch.last_completed_file_idx = file_idx + 1
                    batch.last_completed_line = 0
                    session.commit()

    def _process_chunk(
        self,
        *,
        batch_id: str,
        filename: str,
        chunk_items: list[tuple[int, Any, bool]],
        next_file_idx: int,
        checkpoint_line: int,
    ) -> None:
        t_chunk = time.perf_counter()
        t0 = t_chunk
        parsed_rows: list[tuple[int, ParsedScan]] = []
        rejections: list[RejectionRecord] = []

        for line_number, payload, is_decoded in chunk_items:
            if is_decoded:
                res = validate_parsed_obj(payload, filename=filename, line_number=line_number)
            else:
                res = validate_raw_line(payload, filename=filename, line_number=line_number)
            if isinstance(res, RejectionRecord):
                rejections.append(res)
            else:
                parsed_rows.append((line_number, res))
        validate_s = time.perf_counter() - t0

        t1 = time.perf_counter()
        existing_parcels = self._check_existing_parcels(
            [scan.parcel_id for _, scan in parsed_rows]
        )
        sql_check_s = time.perf_counter() - t1

        valid_parcel_rows: list[tuple[int, ParsedScan]] = []
        for line_number, scan in parsed_rows:
            if scan.parcel_id not in existing_parcels:
                rejections.append(
                    RejectionRecord(
                        filename=filename,
                        line_number=line_number,
                        event_id=scan.event_id,
                        parcel_id=scan.parcel_id,
                        reason="unknown_parcel",
                        detail=f"Parcel '{scan.parcel_id}' does not exist in SQL shipments",
                    )
                )
            else:
                valid_parcel_rows.append((line_number, scan))

        t2 = time.perf_counter()
        candidate_ids = list({scan.event_id for _, scan in valid_parcel_rows})
        nosql_entries = self.nosql_store.get_event_entries_batch(candidate_ids)
        mongo_lookup_s = time.perf_counter() - t2

        intra_chunk_seen: dict[str, EventIndexEntry] = {}
        to_write_nosql: list[tuple[StoredScanDocument, bytes]] = []
        affected_parcels: set[str] = set()
        accepted_delta = 0
        duplicate_delta = 0

        for line_number, scan in valid_parcel_rows:
            existing = intra_chunk_seen.get(scan.event_id) or nosql_entries.get(scan.event_id)

            if existing is None:
                doc = StoredScanDocument(
                    event_id=scan.event_id,
                    parcel_id=scan.parcel_id,
                    kind=scan.kind,
                    occurred_at=scan.occurred_at,
                    occurred_at_epoch=scan.occurred_at_epoch,
                    device_id=scan.device_id,
                    metadata=scan.metadata,
                    batch_id=batch_id,
                    filename=filename,
                    line_number=line_number,
                )
                intra_chunk_seen[scan.event_id] = EventIndexEntry(
                    origin_line_number=line_number,
                    content_hash=scan.content_hash,
                    origin_batch_id=batch_id,
                    origin_filename=filename,
                )
                affected_parcels.add(scan.parcel_id)
                accepted_delta += 1
                to_write_nosql.append((doc, scan.content_hash))
            elif (
                existing.origin_batch_id == batch_id
                and existing.origin_filename == filename
                and existing.origin_line_number == line_number
                and existing.content_hash == scan.content_hash
            ):
                affected_parcels.add(scan.parcel_id)
                accepted_delta += 1
            elif existing.content_hash == scan.content_hash:
                duplicate_delta += 1
            else:
                rejections.append(
                    RejectionRecord(
                        filename=filename,
                        line_number=line_number,
                        event_id=scan.event_id,
                        parcel_id=scan.parcel_id,
                        reason="conflicting_event_id",
                        detail=f"Event ID '{scan.event_id}' already exists with different content",
                    )
                )

        t3 = time.perf_counter()
        if to_write_nosql:
            self.nosql_store.put_scans_batch(to_write_nosql)
        mongo_write_s = time.perf_counter() - t3

        rejections.sort(key=lambda r: r.line_number)
        t4 = time.perf_counter()
        self._commit_chunk_sql(
            batch_id=batch_id,
            rejections=rejections,
            affected_parcels=affected_parcels,
            processed_delta=len(chunk_items),
            accepted_delta=accepted_delta,
            duplicate_delta=duplicate_delta,
            rejected_delta=len(rejections),
            next_file_idx=next_file_idx,
            checkpoint_line=checkpoint_line,
        )
        sql_commit_s = time.perf_counter() - t4

        logger.info(
            "chunk_done batch_id=%s file=%s line=%d rows=%d accepted=%d duplicate=%d rejected=%d "
            "validate_s=%.3f sql_check_s=%.3f mongo_lookup_s=%.3f mongo_write_s=%.3f "
            "sql_commit_s=%.3f chunk_s=%.3f",
            batch_id,
            filename,
            chunk_items[-1][0],
            len(chunk_items),
            accepted_delta,
            duplicate_delta,
            len(rejections),
            validate_s,
            sql_check_s,
            mongo_lookup_s,
            mongo_write_s,
            sql_commit_s,
            time.perf_counter() - t_chunk,
        )

    def _check_existing_parcels(self, parcel_ids: list[str]) -> set[str]:
        if not parcel_ids:
            return set()
        unique_ids = list(dict.fromkeys(parcel_ids))
        existing: set[str] = set()
        with self.session_factory() as session:
            for slice_ids in _chunked(unique_ids, SQL_IN_BATCH_SIZE):
                rows = session.execute(
                    select(Shipment.parcel_id).where(Shipment.parcel_id.in_(slice_ids))
                ).scalars()
                existing.update(rows)
        return existing

    def _commit_chunk_sql(
        self,
        *,
        batch_id: str,
        rejections: list[RejectionRecord],
        affected_parcels: set[str],
        processed_delta: int,
        accepted_delta: int,
        duplicate_delta: int,
        rejected_delta: int,
        next_file_idx: int,
        checkpoint_line: int,
    ) -> None:
        now = utc_now()
        with self.session_factory() as session:
            if rejections:
                rej_rows = [
                    {
                        "batch_id": batch_id,
                        "filename": r.filename,
                        "line_number": r.line_number,
                        "event_id": r.event_id,
                        "parcel_id": r.parcel_id,
                        "reason": r.reason,
                        "detail": r.detail,
                        "created_at": now,
                    }
                    for r in rejections
                ]
                execute_insert_ignore(
                    session,
                    BatchRejection,
                    rej_rows,
                    ["batch_id", "filename", "line_number"],
                )
            if affected_parcels:
                aff_rows = [
                    {"batch_id": batch_id, "parcel_id": pid}
                    for pid in sorted(affected_parcels)
                ]
                execute_insert_ignore(
                    session,
                    BatchAffectedParcel,
                    aff_rows,
                    ["batch_id", "parcel_id"],
                )

            session.execute(
                update(Batch)
                .where(Batch.batch_id == batch_id, Batch.status != "COMPLETED")
                .values(
                    processed_rows=Batch.processed_rows + processed_delta,
                    accepted_count=Batch.accepted_count + accepted_delta,
                    duplicate_count=Batch.duplicate_count + duplicate_delta,
                    rejected_count=Batch.rejected_count + rejected_delta,
                    last_completed_file_idx=next_file_idx,
                    last_completed_line=checkpoint_line,
                )
            )
            session.commit()

    def _reconcile_credits(
        self,
        *,
        batch_id: str,
        should_stop: Callable[[], bool] | None = None,
    ) -> int:
        with self.session_factory() as session:
            affected_ids = list(
                session.execute(
                    select(BatchAffectedParcel.parcel_id)
                    .where(BatchAffectedParcel.batch_id == batch_id)
                    .order_by(BatchAffectedParcel.parcel_id)
                ).scalars()
            )
            if not affected_ids:
                return 0

            now = utc_now()
            total_ledger_written = 0
            total_reversals = 0
            for slice_ids in _chunked(affected_ids, SQL_IN_BATCH_SIZE):
                if should_stop is not None and should_stop():
                    raise BatchInterruptedError("Interrupted during credit reconciliation")
                t_slice = time.perf_counter()
                t_mongo = time.perf_counter()
                timelines = self.nosql_store.get_parcel_timelines_batch(slice_ids)
                mongo_read_s = time.perf_counter() - t_mongo

                t_reconstruct = time.perf_counter()
                shipments = {
                    s.parcel_id: s
                    for s in session.execute(
                        select(Shipment).where(Shipment.parcel_id.in_(slice_ids))
                    ).scalars()
                }

                prev_sums = {
                    pid: int(total)
                    for pid, total in session.execute(
                        select(
                            CreditLedger.parcel_id,
                            func.coalesce(func.sum(CreditLedger.amount_paise), 0),
                        )
                        .where(
                            CreditLedger.parcel_id.in_(slice_ids),
                            CreditLedger.batch_id != batch_id,
                        )
                        .group_by(CreditLedger.parcel_id)
                    ).all()
                }

                already_posted = set(
                    session.execute(
                        select(CreditLedger.parcel_id).where(
                            CreditLedger.batch_id == batch_id,
                            CreditLedger.parcel_id.in_(slice_ids),
                        )
                    ).scalars()
                )

                ledger_inserts: list[dict] = []
                shipment_updates: list[dict] = []
                slice_reversals = 0

                for pid in slice_ids:
                    shipment = shipments[pid]
                    state = reconstruct_parcel_state(
                        timelines.get(pid, []),
                        promised_at=shipment.promised_at,
                        shipping_fee_paise=shipment.shipping_fee_paise,
                    )
                    prev_sum = prev_sums.get(pid, 0)
                    delta = state.target_credit_paise - prev_sum

                    if (
                        delta != 0
                        and pid not in already_posted
                        and state.delivery_event_id is not None
                    ):
                        if delta < 0:
                            slice_reversals += 1
                        ledger_inserts.append(
                            {
                                "parcel_id": pid,
                                "merchant_id": shipment.merchant_id,
                                "batch_id": batch_id,
                                "delivery_event_id": state.delivery_event_id,
                                "amount_paise": delta,
                                "created_at": now,
                            }
                        )

                    shipment_updates.append(
                        {
                            "parcel_id": pid,
                            "current_status": state.current_status,
                            "actual_delivered_at": state.actual_delivered_at,
                            "delivery_event_id": state.delivery_event_id,
                            "net_credit_paise": state.target_credit_paise,
                            "updated_at": now,
                        }
                    )
                reconstruct_s = time.perf_counter() - t_reconstruct

                t_sql_w = time.perf_counter()
                if ledger_inserts:
                    execute_insert_ignore(
                        session,
                        CreditLedger,
                        ledger_inserts,
                        ["batch_id", "parcel_id"],
                    )
                if shipment_updates:
                    session.execute(update(Shipment), shipment_updates)
                sql_write_s = time.perf_counter() - t_sql_w

                total_ledger_written += len(ledger_inserts)
                total_reversals += slice_reversals
                logger.info(
                    "reconcile_slice batch_id=%s parcels=%d ledger_written=%d reversals=%d "
                    "shipments_updated=%d mongo_read_s=%.3f reconstruct_s=%.3f sql_write_s=%.3f slice_s=%.3f",
                    batch_id,
                    len(slice_ids),
                    len(ledger_inserts),
                    slice_reversals,
                    len(shipment_updates),
                    mongo_read_s,
                    reconstruct_s,
                    sql_write_s,
                    time.perf_counter() - t_slice,
                )

            t_commit = time.perf_counter()
            session.commit()
            logger.info(
                "reconcile_done batch_id=%s affected_parcels=%d total_ledger_written=%d "
                "total_reversals=%d commit_s=%.3f",
                batch_id,
                len(affected_ids),
                total_ledger_written,
                total_reversals,
                time.perf_counter() - t_commit,
            )
            return len(affected_ids)
