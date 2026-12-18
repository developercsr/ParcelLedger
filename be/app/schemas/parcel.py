"""Schemas for parcel lookup, timeline, and credit history."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict


class ScanEventOut(BaseModel):
    """Accepted scan document served from MongoDB."""

    event_id: str
    parcel_id: str
    kind: str
    occurred_at: str
    device_id: str
    metadata: dict[str, Any]
    batch_id: str
    filename: str
    line_number: int


class CreditLedgerEntryOut(BaseModel):
    """Append-only credit ledger adjustment row from PostgreSQL."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    parcel_id: str
    merchant_id: str
    batch_id: str
    delivery_event_id: str
    amount_paise: int
    created_at: datetime


class ParcelDetailResponse(BaseModel):
    """Full parcel inspection combining PostgreSQL state/ledger and MongoDB scan timeline."""

    parcel_id: str
    merchant_id: str
    merchant_name: str
    promised_at: datetime
    actual_delivered_at: datetime | None
    delivery_event_id: str | None
    shipping_fee_paise: int
    current_status: str
    net_credit_paise: int
    timeline: list[ScanEventOut]
    credit_history: list[CreditLedgerEntryOut]
