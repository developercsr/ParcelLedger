"""Initial relational schema for parcel ledger.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-18
"""

import sqlalchemy as sa

from alembic import op

revision = "0001_initial_schema"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "merchants",
        sa.Column("merchant_id", sa.String(length=64), primary_key=True),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "shipments",
        sa.Column("parcel_id", sa.String(length=64), primary_key=True),
        sa.Column(
            "merchant_id",
            sa.String(length=64),
            sa.ForeignKey("merchants.merchant_id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("promised_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("shipping_fee_paise", sa.Integer(), nullable=False),
        sa.Column("current_status", sa.String(length=32), nullable=False, server_default="PENDING"),
        sa.Column("actual_delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivery_event_id", sa.String(length=128), nullable=True),
        sa.Column("net_credit_paise", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("shipping_fee_paise >= 0", name="ck_shipments_fee_non_negative"),
    )
    op.create_index("ix_shipments_merchant_status", "shipments", ["merchant_id", "current_status"])

    op.create_table(
        "batches",
        sa.Column("batch_id", sa.String(length=128), primary_key=True),
        sa.Column("submission_seq", sa.Integer(), nullable=False),
        sa.Column("input_path", sa.Text(), nullable=False),
        sa.Column("manifest_hash", sa.String(length=64), nullable=False),
        sa.Column("file_list_json", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="PENDING"),
        sa.Column("worker_mode", sa.String(length=32), nullable=False, server_default="optimized"),
        sa.Column("simulate_failure_after_scans", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("total_rows", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("processed_rows", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("accepted_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("duplicate_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("rejected_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_completed_file_idx", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_completed_line", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("elapsed_seconds", sa.Float(), nullable=True),
    )
    op.create_index("ix_batches_status_seq", "batches", ["status", "submission_seq"])

    op.create_table(
        "batch_rejections",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "batch_id",
            sa.String(length=128),
            sa.ForeignKey("batches.batch_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("line_number", sa.Integer(), nullable=False),
        sa.Column("event_id", sa.String(length=128), nullable=True),
        sa.Column("parcel_id", sa.String(length=64), nullable=True),
        sa.Column("reason", sa.String(length=64), nullable=False),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("batch_id", "filename", "line_number", name="uq_batch_rejection_line"),
    )
    op.create_index("ix_batch_rejections_batch_id", "batch_rejections", ["batch_id", "id"])

    op.create_table(
        "batch_affected_parcels",
        sa.Column(
            "batch_id",
            sa.String(length=128),
            sa.ForeignKey("batches.batch_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "parcel_id",
            sa.String(length=64),
            sa.ForeignKey("shipments.parcel_id", ondelete="CASCADE"),
            primary_key=True,
        ),
    )

    op.create_table(
        "credit_ledger",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "parcel_id",
            sa.String(length=64),
            sa.ForeignKey("shipments.parcel_id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "merchant_id",
            sa.String(length=64),
            sa.ForeignKey("merchants.merchant_id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "batch_id",
            sa.String(length=128),
            sa.ForeignKey("batches.batch_id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("delivery_event_id", sa.String(length=128), nullable=False),
        sa.Column("amount_paise", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("amount_paise != 0", name="ck_ledger_nonzero_amount"),
        sa.UniqueConstraint("batch_id", "parcel_id", name="uq_ledger_batch_parcel"),
    )
    op.create_index("ix_ledger_parcel_id", "credit_ledger", ["parcel_id", "id"])
    op.create_index("ix_ledger_merchant_batch", "credit_ledger", ["merchant_id", "batch_id"])
    op.create_index("ix_ledger_batch_id", "credit_ledger", ["batch_id"])


def downgrade() -> None:
    op.drop_table("credit_ledger")
    op.drop_table("batch_affected_parcels")
    op.drop_table("batch_rejections")
    op.drop_table("batches")
    op.drop_table("shipments")
    op.drop_table("merchants")
