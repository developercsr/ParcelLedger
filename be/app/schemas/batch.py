"""Schemas for batch job submission, monitoring, and rejected rows."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class BatchResponse(BaseModel):
    """Batch job status, progress, and outcome counts."""

    model_config = ConfigDict(from_attributes=True)

    batch_id: str
    status: str
    total_rows: int
    accepted_count: int
    duplicate_count: int
    rejected_count: int
    rejection_breakdown: dict[str, int] = Field(default_factory=dict)
    progress_percent: float
    elapsed_seconds: float | None
    error_message: str | None


class BatchRejectionResponse(BaseModel):
    """Single rejected scan line record."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    batch_id: str
    filename: str
    line_number: int
    event_id: str | None
    parcel_id: str | None
    reason: str
    detail: str | None
    created_at: datetime


class PaginatedRejectionsResponse(BaseModel):
    """Paginated error inspection response for a batch."""

    batch_id: str
    total: int
    limit: int
    offset: int
    items: list[BatchRejectionResponse]
