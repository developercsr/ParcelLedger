"""Batch Monitor endpoints: upload JSON/JSONL batches, inspect status/errors, and retry."""

import json
import logging
import re
import shutil
import time
import uuid
from dataclasses import asdict
from pathlib import Path

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import get_batch_worker, get_db_session
from app.db.models import Batch, BatchRejection, utc_now
from app.schemas.batch import (
    BatchRejectionResponse,
    BatchResponse,
    PaginatedRejectionsResponse,
)
from app.services.credits import ensure_utc
from app.services.validation import InputFileSpec, resolve_input_manifest
from app.worker.runner import BatchWorker

router = APIRouter(prefix="/batches", tags=["batches"])
logger = logging.getLogger("parcel_ledger.api.batches")

ALLOWED_UPLOAD_EXTENSIONS = frozenset({".json", ".jsonl", ".ndjson"})
UPLOAD_CHUNK_BYTES = 1024 * 1024


def _safe_dirname(batch_id: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", batch_id).strip("._")
    return cleaned or f"batch-{uuid.uuid4().hex[:8]}"


def _load_rejection_breakdowns(
    session: Session, batch_ids: list[str]
) -> dict[str, dict[str, int]]:
    if not batch_ids:
        return {}
    rows = session.execute(
        select(BatchRejection.batch_id, BatchRejection.reason, func.count(BatchRejection.id))
        .where(BatchRejection.batch_id.in_(batch_ids))
        .group_by(BatchRejection.batch_id, BatchRejection.reason)
    ).all()
    out: dict[str, dict[str, int]] = {}
    for bid, reason, cnt in rows:
        out.setdefault(bid, {})[reason] = int(cnt)
    return out


def _to_batch_response(
    batch: Batch, rejection_breakdown: dict[str, int] | None = None
) -> BatchResponse:
    total = batch.total_rows
    counted = batch.accepted_count + batch.duplicate_count + batch.rejected_count
    progress = (
        round(min(100.0, (counted / total) * 100.0), 2)
        if total > 0
        else (100.0 if batch.status == "COMPLETED" else 0.0)
    )
    elapsed = batch.elapsed_seconds
    if elapsed is None and batch.started_at is not None and batch.status == "RUNNING":
        elapsed = round((utc_now() - ensure_utc(batch.started_at)).total_seconds(), 3)

    return BatchResponse(
        batch_id=batch.batch_id,
        status=batch.status,
        total_rows=total,
        accepted_count=batch.accepted_count,
        duplicate_count=batch.duplicate_count,
        rejected_count=batch.rejected_count,
        rejection_breakdown=rejection_breakdown or {},
        progress_percent=progress,
        elapsed_seconds=elapsed,
        error_message=batch.error_message,
    )


def _submit_or_replay_batch(
    *,
    batch_id: str,
    input_path: str,
    files: list[InputFileSpec],
    manifest_hash: str,
    total_rows: int,
    request: Request,
    response: Response,
    session: Session,
    worker: BatchWorker,
) -> BatchResponse:
    """Create, replay, or reject a batch job."""
    existing = session.get(Batch, batch_id)

    if existing is not None:
        if existing.manifest_hash != manifest_hash:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Batch '{batch_id}' already exists with different input content.",
            )
        if existing.status == "COMPLETED":
            response.status_code = status.HTTP_200_OK
            breakdowns = _load_rejection_breakdowns(session, [existing.batch_id])
            return _to_batch_response(existing, breakdowns.get(existing.batch_id))
        if existing.status in ("PENDING", "RUNNING", "SCANS_STORED"):
            if request.app.state.settings.enable_embedded_worker:
                worker.enqueue(existing.batch_id)
            response.status_code = status.HTTP_202_ACCEPTED
            return _to_batch_response(existing)

        existing.status = "PENDING"
        existing.error_message = None
        session.commit()
        session.refresh(existing)
        if request.app.state.settings.enable_embedded_worker:
            worker.enqueue(existing.batch_id)
        response.status_code = status.HTTP_202_ACCEPTED
        return _to_batch_response(existing)

    max_seq = session.execute(select(func.coalesce(func.max(Batch.submission_seq), 0))).scalar_one()

    batch = Batch(
        batch_id=batch_id,
        submission_seq=int(max_seq) + 1,
        input_path=input_path,
        manifest_hash=manifest_hash,
        file_list_json=json.dumps([asdict(f) for f in files]),
        status="PENDING",
        worker_mode="optimized",
        simulate_failure_after_scans=False,
        total_rows=total_rows,
    )
    session.add(batch)
    session.commit()
    session.refresh(batch)

    if request.app.state.settings.enable_embedded_worker:
        session.close()
        worker.enqueue(batch.batch_id)
        if not worker.wait_for_batch(batch.batch_id):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"Server shutting down; batch '{batch_id}' will resume on restart.",
            )
        done_batch = session.get(Batch, batch_id)
        if done_batch is not None:
            breakdowns = _load_rejection_breakdowns(session, [done_batch.batch_id])
            response.status_code = status.HTTP_200_OK
            return _to_batch_response(done_batch, breakdowns.get(done_batch.batch_id))

    response.status_code = status.HTTP_202_ACCEPTED
    return _to_batch_response(batch)


def _stream_uploads_to_staging(uploads: list[UploadFile], staging_dir: Path) -> None:
    """Stream uploaded JSON/JSONL files to a staging directory in bounded memory."""
    if not uploads:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No files uploaded.")

    seen_names: set[str] = set()
    staging_dir.mkdir(parents=True, exist_ok=True)

    for upload in uploads:
        raw_name = Path(upload.filename or "").name
        if not raw_name:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Uploaded file must include a filename.",
            )
        if Path(raw_name).suffix.lower() not in ALLOWED_UPLOAD_EXTENSIONS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unsupported file extension for '{raw_name}'. Allowed: .json, .jsonl, .ndjson",
            )
        if raw_name in seen_names:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Duplicate filename '{raw_name}' in upload batch.",
            )
        seen_names.add(raw_name)

        dest_path = staging_dir / raw_name
        with open(dest_path, "wb") as out_fh:
            while True:
                chunk = upload.file.read(UPLOAD_CHUNK_BYTES)
                if not chunk:
                    break
                out_fh.write(chunk)


def _handle_upload_batch(
    *,
    uploads: list[UploadFile],
    batch_id: str,
    request: Request,
    response: Response,
    session: Session,
    worker: BatchWorker,
) -> BatchResponse:
    upload_root = Path(request.app.state.settings.upload_dir)
    upload_root.mkdir(parents=True, exist_ok=True)
    staging_dir = upload_root / f".staging-{uuid.uuid4().hex}"
    t_upload = time.perf_counter()

    try:
        _stream_uploads_to_staging(uploads, staging_dir)
        files, manifest_hash, total_rows = resolve_input_manifest(staging_dir)
        logger.info(
            "upload_received batch_id=%s files=%d total_rows=%d upload_s=%.3f",
            batch_id,
            len(files),
            total_rows,
            time.perf_counter() - t_upload,
        )

        existing = session.get(Batch, batch_id)
        if existing is not None:
            result = _submit_or_replay_batch(
                batch_id=batch_id,
                input_path=existing.input_path,
                files=files,
                manifest_hash=manifest_hash,
                total_rows=total_rows,
                request=request,
                response=response,
                session=session,
                worker=worker,
            )
        else:
            target_dir = upload_root / f"{_safe_dirname(batch_id)}-{uuid.uuid4().hex[:6]}"
            shutil.move(str(staging_dir), str(target_dir))
            final_files, final_hash, final_rows = resolve_input_manifest(target_dir)

            result = _submit_or_replay_batch(
                batch_id=batch_id,
                input_path=str(target_dir),
                files=final_files,
                manifest_hash=final_hash,
                total_rows=final_rows,
                request=request,
                response=response,
                session=session,
                worker=worker,
            )

        if (
            result.status in ("PENDING", "RUNNING", "SCANS_STORED")
            and request.app.state.settings.enable_embedded_worker
        ):
            session.close()
            if not worker.wait_for_batch(batch_id):
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail=f"Server shutting down; batch '{batch_id}' will resume on restart.",
                )
            done_batch = session.get(Batch, batch_id)
            if done_batch is not None:
                breakdowns = _load_rejection_breakdowns(session, [done_batch.batch_id])
                response.status_code = status.HTTP_200_OK
                return _to_batch_response(done_batch, breakdowns.get(done_batch.batch_id))

        return result
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    finally:
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)
        for upload in uploads:
            upload.file.close()


@router.post("/upload", response_model=BatchResponse)
def upload_batch_scans(
    request: Request,
    response: Response,
    files: list[UploadFile] = File(..., description="One or more .json (event list) or .jsonl/.ndjson files"),
    batch_id: str = Form(default="", max_length=128, description="Optional batch ID (auto-generated if blank)"),
    session: Session = Depends(get_db_session),
    worker: BatchWorker = Depends(get_batch_worker),
) -> BatchResponse:
    """Upload .json or .jsonl scan files and wait until worker processing completes."""
    resolved_id = batch_id.strip() or f"batch-{uuid.uuid4().hex[:12]}"
    return _handle_upload_batch(
        uploads=files,
        batch_id=resolved_id,
        request=request,
        response=response,
        session=session,
        worker=worker,
    )


@router.get("", response_model=list[BatchResponse])
def list_batches(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_db_session),
) -> list[BatchResponse]:
    """List submitted batches ordered by most recent submission sequence."""
    batches = list(
        session.execute(
            select(Batch).order_by(Batch.submission_seq.desc()).limit(limit).offset(offset)
        ).scalars()
    )
    breakdowns = _load_rejection_breakdowns(session, [b.batch_id for b in batches])
    return [_to_batch_response(b, breakdowns.get(b.batch_id)) for b in batches]


@router.get("/{batch_id}/errors", response_model=PaginatedRejectionsResponse)
def get_batch_errors(
    batch_id: str,
    reason: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_db_session),
) -> PaginatedRejectionsResponse:
    """Inspect rejected rows recorded for a batch."""
    batch = session.get(Batch, batch_id)
    if batch is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Batch not found")

    filters = [BatchRejection.batch_id == batch_id]
    if reason:
        filters.append(BatchRejection.reason == reason)

    total = session.execute(select(func.count(BatchRejection.id)).where(*filters)).scalar_one()
    rows = session.execute(
        select(BatchRejection)
        .where(*filters)
        .order_by(BatchRejection.id.asc())
        .limit(limit)
        .offset(offset)
    ).scalars()

    return PaginatedRejectionsResponse(
        batch_id=batch_id,
        total=int(total),
        limit=limit,
        offset=offset,
        items=[BatchRejectionResponse.model_validate(r) for r in rows],
    )


@router.post("/{batch_id}/retry", response_model=BatchResponse)
def retry_batch(
    batch_id: str,
    request: Request,
    response: Response,
    session: Session = Depends(get_db_session),
    worker: BatchWorker = Depends(get_batch_worker),
) -> BatchResponse:
    """Retry a failed/interrupted batch or idempotently verify a completed batch."""
    batch = session.get(Batch, batch_id)
    if batch is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Batch not found")

    try:
        _, current_manifest_hash, _ = resolve_input_manifest(batch.input_path)
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    if current_manifest_hash != batch.manifest_hash:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Input files for batch '{batch_id}' changed; cannot replay or retry under same ID.",
        )

    if batch.status == "COMPLETED":
        response.status_code = status.HTTP_200_OK
        breakdowns = _load_rejection_breakdowns(session, [batch.batch_id])
        return _to_batch_response(batch, breakdowns.get(batch.batch_id))

    if batch.status == "FAILED":
        batch.status = "PENDING"
        batch.error_message = None
        session.commit()
        session.refresh(batch)

    if request.app.state.settings.enable_embedded_worker:
        session.close()
        worker.enqueue(batch.batch_id)
        if not worker.wait_for_batch(batch.batch_id):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"Server shutting down; batch '{batch_id}' will resume on restart.",
            )
        done_batch = session.get(Batch, batch_id)
        if done_batch is not None:
            breakdowns = _load_rejection_breakdowns(session, [done_batch.batch_id])
            response.status_code = status.HTTP_200_OK
            return _to_batch_response(done_batch, breakdowns.get(done_batch.batch_id))

    response.status_code = status.HTTP_202_ACCEPTED
    return _to_batch_response(batch)
