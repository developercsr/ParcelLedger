"""SQLAlchemy ORM models for the relational store."""

from datetime import UTC, datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utc_now() -> datetime:
    """Return current UTC timestamp."""
    return datetime.now(UTC)


class Base(DeclarativeBase):
    """Base declarative class."""


class Merchant(Base):
    """Merchant owning shipped parcels."""

    __tablename__ = "merchants"

    merchant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    shipments: Mapped[list["Shipment"]] = relationship(back_populates="merchant")


class Shipment(Base):
    """Seeded parcel shipment and derived delivery/credit summary."""

    __tablename__ = "shipments"
    __table_args__ = (
        CheckConstraint("shipping_fee_paise >= 0", name="ck_shipments_fee_non_negative"),
        Index("ix_shipments_merchant_status", "merchant_id", "current_status"),
    )

    parcel_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    merchant_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("merchants.merchant_id", ondelete="RESTRICT"), nullable=False
    )
    promised_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    shipping_fee_paise: Mapped[int] = mapped_column(Integer, nullable=False)

    # Derived summary fields owned by SQL, recalculated from NoSQL scan timeline
    current_status: Mapped[str] = mapped_column(String(32), nullable=False, default="PENDING")
    actual_delivered_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    delivery_event_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    net_credit_paise: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )

    merchant: Mapped[Merchant] = relationship(back_populates="shipments")
    ledger_entries: Mapped[list["CreditLedger"]] = relationship(
        back_populates="shipment", order_by="CreditLedger.id"
    )


class Batch(Base):
    """Batch import job tracking progress, counts, and idempotency manifest."""

    __tablename__ = "batches"
    __table_args__ = (
        Index("ix_batches_status_seq", "status", "submission_seq"),
    )

    batch_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    submission_seq: Mapped[int] = mapped_column(Integer, nullable=False)
    input_path: Mapped[str] = mapped_column(Text, nullable=False)
    manifest_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    file_list_json: Mapped[str] = mapped_column(Text, nullable=False)

    status: Mapped[str] = mapped_column(String(32), nullable=False, default="PENDING")
    worker_mode: Mapped[str] = mapped_column(String(32), nullable=False, default="optimized")
    simulate_failure_after_scans: Mapped[bool] = mapped_column(nullable=False, default=False)

    total_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    processed_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    accepted_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    duplicate_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rejected_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Checkpoint for resumable chunked processing
    last_completed_file_idx: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_completed_line: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    elapsed_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)


class BatchRejection(Base):
    """Rejected input lines recorded with batch, filename, line number, and reason."""

    __tablename__ = "batch_rejections"
    __table_args__ = (
        UniqueConstraint("batch_id", "filename", "line_number", name="uq_batch_rejection_line"),
        Index("ix_batch_rejections_batch_id", "batch_id", "id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    batch_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("batches.batch_id", ondelete="CASCADE"), nullable=False
    )
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    line_number: Mapped[int] = mapped_column(Integer, nullable=False)
    event_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    parcel_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reason: Mapped[str] = mapped_column(String(64), nullable=False)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )


class BatchAffectedParcel(Base):
    """Tracks parcels touched by accepted scans in a batch for crash-safe recalculation."""

    __tablename__ = "batch_affected_parcels"

    batch_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("batches.batch_id", ondelete="CASCADE"), primary_key=True
    )
    parcel_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("shipments.parcel_id", ondelete="CASCADE"), primary_key=True
    )


class CreditLedger(Base):
    """Append-only financial credit/reversal ledger per parcel and batch."""

    __tablename__ = "credit_ledger"
    __table_args__ = (
        UniqueConstraint("batch_id", "parcel_id", name="uq_ledger_batch_parcel"),
        CheckConstraint("amount_paise != 0", name="ck_ledger_nonzero_amount"),
        Index("ix_ledger_parcel_id", "parcel_id", "id"),
        Index("ix_ledger_merchant_batch", "merchant_id", "batch_id"),
        Index("ix_ledger_batch_id", "batch_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parcel_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("shipments.parcel_id", ondelete="RESTRICT"), nullable=False
    )
    merchant_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("merchants.merchant_id", ondelete="RESTRICT"), nullable=False
    )
    batch_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("batches.batch_id", ondelete="RESTRICT"), nullable=False
    )
    delivery_event_id: Mapped[str] = mapped_column(String(128), nullable=False)
    amount_paise: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    shipment: Mapped[Shipment] = relationship(back_populates="ledger_entries")
