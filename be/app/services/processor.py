"""Bounded-chunk batch processor with timing logs and crash-safe recovery."""

import json
import logging
import math
import multiprocessing
import os
import time
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from multiprocessing.pool import ApplyResult
from typing import Any

from sqlalchemy import case, func, select, text, update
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
from app.db.sql import (
    bulk_update_shipments,
    execute_insert_ignore,
    in_str_filter,
    set_local_async_commit,
)
from app.services.credits import ensure_utc, reconstruct_parcel_state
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
MAX_PARCEL_CACHE_SIZE = 250_000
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


def _validate_chunk_items(
    filename: str,
    chunk_items: list[tuple[int, Any, bool]],
) -> tuple[list[tuple[int, ParsedScan]], list[RejectionRecord], float]:
    """Parse, validate, and hash a chunk of events (safe for multiprocessing.Pool)."""
    t0 = time.perf_counter()
    parsed_rows: list[tuple[int, ParsedScan]] = []
    rejections: list[RejectionRecord] = []

    for line_number, payload, is_decoded in chunk_items:
        res = (
            validate_parsed_obj(payload, filename=filename, line_number=line_number)
            if is_decoded
            else validate_raw_line(payload, filename=filename, line_number=line_number)
        )
        if isinstance(res, RejectionRecord):
            rejections.append(res)
        else:
            parsed_rows.append((line_number, res))

    return parsed_rows, rejections, time.perf_counter() - t0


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
                    total_rows=total_rows,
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
                total_elapsed = (batch.elapsed_seconds or 0.0) + elapsed
                batch.status = "COMPLETED"
                batch.completed_at = utc_now()
                batch.elapsed_seconds = total_elapsed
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
                    elapsed_seconds=total_elapsed,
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

    def _iter_file_chunks(
        self,
        *,
        spec: InputFileSpec,
        file_idx: int,
        min_line: int,
    ) -> Iterator[tuple[list[tuple[int, Any, bool]], int, int]]:
        chunk_items: list[tuple[int, Any, bool]] = []
        last_line_seen = min_line

        if is_json_array_file(spec.abs_path):
            for item_num, obj in iter_json_array_items(spec.abs_path, start_index=min_line):
                last_line_seen = item_num
                chunk_items.append((item_num, obj, True))
                if len(chunk_items) >= self.chunk_size:
                    yield list(chunk_items), file_idx, item_num
                    chunk_items.clear()
        else:
            with open(spec.abs_path, encoding="utf-8") as fh:
                for line_number, raw_line in enumerate(fh, start=1):
                    if line_number <= min_line:
                        continue
                    last_line_seen = line_number
                    chunk_items.append((line_number, raw_line, False))
                    if len(chunk_items) >= self.chunk_size:
                        yield list(chunk_items), file_idx, line_number
                        chunk_items.clear()

        if chunk_items:
            yield list(chunk_items), file_idx + 1, 0
        elif last_line_seen > min_line or file_idx >= 0:
            yield [], file_idx + 1, 0

    def _ingest_files(
        self,
        *,
        batch_id: str,
        files: list[InputFileSpec],
        total_rows: int,
        resume_file_idx: int,
        resume_line: int,
        should_stop: Callable[[], bool] | None = None,
    ) -> None:
        use_mp = total_rows > self.chunk_size
        est_chunks = max(1, math.ceil(total_rows / self.chunk_size))
        workers = min(4, max(2, os.cpu_count() or 2), est_chunks) if use_mp else 1
        logger.info(
            "ingest_mode batch_id=%s mode=%s total_rows=%d chunk_size=%d workers=%d",
            batch_id,
            "multiprocessing" if use_mp else "normal",
            total_rows,
            self.chunk_size,
            workers,
        )

        known_valid_parcels: set[str] = set()
        known_invalid_parcels: set[str] = set()
        recorded_affected_parcels: set[str] = set()

        if not use_mp:
            for file_idx in range(resume_file_idx, len(files)):
                if should_stop is not None and should_stop():
                    raise BatchInterruptedError("Interrupted during file ingestion")
                spec = files[file_idx]
                min_line = resume_line if file_idx == resume_file_idx else 0
                for chunk_items, next_file_idx, checkpoint_line in self._iter_file_chunks(
                    spec=spec, file_idx=file_idx, min_line=min_line
                ):
                    if should_stop is not None and should_stop():
                        raise BatchInterruptedError("Interrupted during chunk ingestion")
                    if not chunk_items:
                        self._advance_empty_file_checkpoint(batch_id, next_file_idx)
                        continue
                    parsed_rows, rejections, validate_s = _validate_chunk_items(
                        spec.rel_name, chunk_items
                    )
                    self._commit_validated_chunk(
                        batch_id=batch_id,
                        filename=spec.rel_name,
                        row_count=len(chunk_items),
                        last_line=chunk_items[-1][0],
                        parsed_rows=parsed_rows,
                        rejections=rejections,
                        validate_s=validate_s,
                        next_file_idx=next_file_idx,
                        checkpoint_line=checkpoint_line,
                        known_valid_parcels=known_valid_parcels,
                        known_invalid_parcels=known_invalid_parcels,
                        recorded_affected_parcels=recorded_affected_parcels,
                    )
            return

        max_in_flight = workers * 2
        pending: deque[
            tuple[
                ApplyResult[tuple[list[tuple[int, ParsedScan]], list[RejectionRecord], float]],
                str,
                int,
                int,
                int,
                int,
            ]
        ] = deque()

        def _drain_oldest() -> None:
            async_res, fname, r_count, l_num, n_fidx, cp_line = pending.popleft()
            while True:
                if should_stop is not None and should_stop():
                    raise BatchInterruptedError("Interrupted during multiprocessing ingestion")
                try:
                    parsed_rows, rejections, validate_s = async_res.get(timeout=0.25)
                    break
                except multiprocessing.TimeoutError:
                    continue
            self._commit_validated_chunk(
                batch_id=batch_id,
                filename=fname,
                row_count=r_count,
                last_line=l_num,
                parsed_rows=parsed_rows,
                rejections=rejections,
                validate_s=validate_s,
                next_file_idx=n_fidx,
                checkpoint_line=cp_line,
                known_valid_parcels=known_valid_parcels,
                known_invalid_parcels=known_invalid_parcels,
                recorded_affected_parcels=recorded_affected_parcels,
            )

        mp_ctx = multiprocessing.get_context("spawn")
        pool = mp_ctx.Pool(processes=workers)
        try:
            for file_idx in range(resume_file_idx, len(files)):
                if should_stop is not None and should_stop():
                    raise BatchInterruptedError("Interrupted during multiprocessing ingestion")
                spec = files[file_idx]
                min_line = resume_line if file_idx == resume_file_idx else 0
                for chunk_items, next_file_idx, checkpoint_line in self._iter_file_chunks(
                    spec=spec, file_idx=file_idx, min_line=min_line
                ):
                    if not chunk_items:
                        while pending:
                            _drain_oldest()
                        self._advance_empty_file_checkpoint(batch_id, next_file_idx)
                        continue
                    async_res = pool.apply_async(
                        _validate_chunk_items, (spec.rel_name, chunk_items)
                    )
                    pending.append(
                        (
                            async_res,
                            spec.rel_name,
                            len(chunk_items),
                            chunk_items[-1][0],
                            next_file_idx,
                            checkpoint_line,
                        )
                    )
                    if len(pending) >= max_in_flight:
                        _drain_oldest()
            while pending:
                _drain_oldest()
        except BaseException:
            pool.terminate()
            pool.join()
            raise
        else:
            pool.close()
            pool.join()

    def _advance_empty_file_checkpoint(self, batch_id: str, next_file_idx: int) -> None:
        with self.session_factory() as session:
            batch = session.get(Batch, batch_id)
            assert batch is not None
            batch.last_completed_file_idx = next_file_idx
            batch.last_completed_line = 0
            session.commit()

    def _commit_validated_chunk(
        self,
        *,
        batch_id: str,
        filename: str,
        row_count: int,
        last_line: int,
        parsed_rows: list[tuple[int, ParsedScan]],
        rejections: list[RejectionRecord],
        validate_s: float,
        next_file_idx: int,
        checkpoint_line: int,
        known_valid_parcels: set[str] | None = None,
        known_invalid_parcels: set[str] | None = None,
        recorded_affected_parcels: set[str] | None = None,
    ) -> None:
        t_chunk = time.perf_counter()
        rejections = list(rejections)

        t1 = time.perf_counter()
        existing_parcels = self._check_existing_parcels(
            [scan.parcel_id for _, scan in parsed_rows],
            known_valid=known_valid_parcels,
            known_invalid=known_invalid_parcels,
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
        first_chunk_docs: list[tuple[StoredScanDocument, bytes]] = []
        first_seen_in_chunk: set[str] = set()
        for line_number, scan in valid_parcel_rows:
            if scan.event_id not in first_seen_in_chunk:
                first_seen_in_chunk.add(scan.event_id)
                first_chunk_docs.append(
                    (
                        StoredScanDocument(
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
                        ),
                        scan.content_hash,
                    )
                )
        collided_entries = self.nosql_store.put_scans_optimistic(first_chunk_docs)
        mongo_io_s = time.perf_counter() - t2

        intra_chunk_seen: dict[str, EventIndexEntry] = {}
        affected_parcels: set[str] = set()
        accepted_delta = 0
        duplicate_delta = 0

        for line_number, scan in valid_parcel_rows:
            existing = intra_chunk_seen.get(scan.event_id) or collided_entries.get(scan.event_id)

            if existing is None:
                intra_chunk_seen[scan.event_id] = EventIndexEntry(
                    origin_line_number=line_number,
                    content_hash=scan.content_hash,
                    origin_batch_id=batch_id,
                    origin_filename=filename,
                )
                affected_parcels.add(scan.parcel_id)
                accepted_delta += 1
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

        rejections.sort(key=lambda r: r.line_number)
        t4 = time.perf_counter()
        self._commit_chunk_sql(
            batch_id=batch_id,
            rejections=rejections,
            affected_parcels=affected_parcels,
            processed_delta=row_count,
            accepted_delta=accepted_delta,
            duplicate_delta=duplicate_delta,
            rejected_delta=len(rejections),
            next_file_idx=next_file_idx,
            checkpoint_line=checkpoint_line,
            recorded_affected_parcels=recorded_affected_parcels,
        )
        sql_commit_s = time.perf_counter() - t4

        logger.info(
            "chunk_done batch_id=%s file=%s line=%d rows=%d accepted=%d duplicate=%d rejected=%d "
            "validate_s=%.3f sql_check_s=%.3f mongo_io_s=%.3f mongo_collisions=%d "
            "sql_commit_s=%.3f chunk_s=%.3f",
            batch_id,
            filename,
            last_line,
            row_count,
            accepted_delta,
            duplicate_delta,
            len(rejections),
            validate_s,
            sql_check_s,
            mongo_io_s,
            len(collided_entries),
            sql_commit_s,
            time.perf_counter() - t_chunk,
        )

    def _check_existing_parcels(
        self,
        parcel_ids: list[str],
        *,
        known_valid: set[str] | None = None,
        known_invalid: set[str] | None = None,
    ) -> set[str]:
        if not parcel_ids:
            return set()
        unique_ids = list(dict.fromkeys(parcel_ids))
        existing: set[str] = set()
        unseen_ids: list[str] = []

        for pid in unique_ids:
            if known_valid is not None and pid in known_valid:
                existing.add(pid)
            elif known_invalid is not None and pid in known_invalid:
                continue
            else:
                unseen_ids.append(pid)

        if unseen_ids:
            found_sql: set[str] = set()
            with self.session_factory() as session:
                for slice_ids in _chunked(unseen_ids, SQL_IN_BATCH_SIZE):
                    rows = session.execute(
                        select(Shipment.parcel_id).where(
                            in_str_filter(session, Shipment.parcel_id, slice_ids)
                        )
                    ).scalars()
                    found_sql.update(rows)

            existing.update(found_sql)
            for pid in unseen_ids:
                if pid in found_sql:
                    if known_valid is not None and len(known_valid) < MAX_PARCEL_CACHE_SIZE:
                        known_valid.add(pid)
                elif known_invalid is not None and len(known_invalid) < MAX_PARCEL_CACHE_SIZE:
                    known_invalid.add(pid)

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
        recorded_affected_parcels: set[str] | None = None,
    ) -> None:
        now = utc_now()
        new_affected = (
            [pid for pid in sorted(affected_parcels) if pid not in recorded_affected_parcels]
            if recorded_affected_parcels is not None
            else sorted(affected_parcels)
        )
        with self.session_factory() as session:
            set_local_async_commit(session)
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
            if new_affected:
                aff_rows = [{"batch_id": batch_id, "parcel_id": pid} for pid in new_affected]
                execute_insert_ignore(
                    session,
                    BatchAffectedParcel,
                    aff_rows,
                    ["batch_id", "parcel_id"],
                )
                if recorded_affected_parcels is not None:
                    for pid in new_affected:
                        if len(recorded_affected_parcels) < MAX_PARCEL_CACHE_SIZE:
                            recorded_affected_parcels.add(pid)
                        else:
                            break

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
                        select(Shipment).where(
                            in_str_filter(session, Shipment.parcel_id, slice_ids)
                        )
                    ).scalars()
                }

                ledger_stats = session.execute(
                    select(
                        CreditLedger.parcel_id,
                        func.coalesce(
                            func.sum(
                                case(
                                    (
                                        CreditLedger.batch_id != batch_id,
                                        CreditLedger.amount_paise,
                                    ),
                                    else_=0,
                                )
                            ),
                            0,
                        ),
                        func.max(case((CreditLedger.batch_id == batch_id, 1), else_=0)),
                    )
                    .where(in_str_filter(session, CreditLedger.parcel_id, slice_ids))
                    .group_by(CreditLedger.parcel_id)
                ).all()
                prev_sums: dict[str, int] = {}
                already_posted: set[str] = set()
                for pid, total_val, posted_val in ledger_stats:
                    pid_str = pid if isinstance(pid, str) else str(pid)
                    prev_sums[pid_str] = (
                        total_val if isinstance(total_val, int) else int(str(total_val))
                    )
                    if posted_val == 1:
                        already_posted.add(pid_str)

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

                    existing_delivered = (
                        ensure_utc(shipment.actual_delivered_at)
                        if shipment.actual_delivered_at is not None
                        else None
                    )
                    target_delivered = (
                        ensure_utc(state.actual_delivered_at)
                        if state.actual_delivered_at is not None
                        else None
                    )
                    if (
                        shipment.current_status != state.current_status
                        or existing_delivered != target_delivered
                        or shipment.delivery_event_id != state.delivery_event_id
                        or shipment.net_credit_paise != state.target_credit_paise
                    ):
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
                    bulk_update_shipments(session, shipment_updates, now)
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
