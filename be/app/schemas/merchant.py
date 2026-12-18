"""Schemas for merchant credit ledger reporting."""

from datetime import datetime

from pydantic import BaseModel


class MerchantReportRow(BaseModel):
    """Ledger adjustment drill-down row."""

    ledger_id: int
    parcel_id: str
    merchant_id: str
    merchant_name: str
    batch_id: str
    delivery_event_id: str
    amount_paise: int
    current_status: str
    shipping_fee_paise: int
    net_credit_paise: int
    created_at: datetime


class MerchantReportResponse(BaseModel):
    """Aggregated positive credits, reversals, and net change from SQL ledger."""

    merchant_id: str
    batch_id: str | None
    positive_credits_paise: int
    reversals_paise: int
    net_change_paise: int
    affected_parcel_count: int
    total_entries: int
    limit: int
    offset: int
    entries: list[MerchantReportRow]
