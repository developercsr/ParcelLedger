"""Merchant Report endpoint querying the append-only SQL credit ledger."""

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.api.deps import get_db_session
from app.db.models import CreditLedger, Merchant, Shipment
from app.schemas.merchant import MerchantReportResponse, MerchantReportRow

router = APIRouter(prefix="/merchants", tags=["merchants"])


@router.get("/report", response_model=MerchantReportResponse)
def get_merchant_report(
    merchant_id: str = Query(..., min_length=1, description="Required merchant ID"),
    batch_id: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_db_session),
) -> MerchantReportResponse:
    """Filter SQL credit ledger for a specific merchant (optionally scoped by batch)."""
    clean_merchant_id = merchant_id.strip()
    if not clean_merchant_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="merchant_id is required",
        )
    merchant = session.get(Merchant, clean_merchant_id)
    if merchant is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Merchant '{clean_merchant_id}' not found",
        )

    filters = [CreditLedger.merchant_id == clean_merchant_id]
    if batch_id:
        filters.append(CreditLedger.batch_id == batch_id)

    agg = session.execute(
        select(
            func.coalesce(
                func.sum(case((CreditLedger.amount_paise > 0, CreditLedger.amount_paise), else_=0)),
                0,
            ),
            func.coalesce(
                func.sum(case((CreditLedger.amount_paise < 0, CreditLedger.amount_paise), else_=0)),
                0,
            ),
            func.coalesce(func.sum(CreditLedger.amount_paise), 0),
            func.count(func.distinct(CreditLedger.parcel_id)),
            func.count(CreditLedger.id),
        ).where(*filters)
    ).one()

    positive_credits = int(agg[0] or 0)
    reversals = int(agg[1] or 0)
    net_change = int(agg[2] or 0)
    affected_parcels = int(agg[3] or 0)
    total_entries = int(agg[4] or 0)

    rows = session.execute(
        select(CreditLedger, Merchant.name, Shipment)
        .join(Merchant, CreditLedger.merchant_id == Merchant.merchant_id)
        .join(Shipment, CreditLedger.parcel_id == Shipment.parcel_id)
        .where(*filters)
        .order_by(CreditLedger.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()

    return MerchantReportResponse(
        merchant_id=clean_merchant_id,
        batch_id=batch_id,
        positive_credits_paise=positive_credits,
        reversals_paise=reversals,
        net_change_paise=net_change,
        affected_parcel_count=affected_parcels,
        total_entries=total_entries,
        limit=limit,
        offset=offset,
        entries=[
            MerchantReportRow(
                ledger_id=entry.id,
                parcel_id=entry.parcel_id,
                merchant_id=entry.merchant_id,
                merchant_name=m_name,
                batch_id=entry.batch_id,
                delivery_event_id=entry.delivery_event_id,
                amount_paise=entry.amount_paise,
                current_status=shipment.current_status,
                shipping_fee_paise=shipment.shipping_fee_paise,
                net_credit_paise=shipment.net_credit_paise,
                created_at=entry.created_at,
            )
            for entry, m_name, shipment in rows
        ],
    )
