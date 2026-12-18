"""Parcel Search endpoint combining PostgreSQL state/ledger and MongoDB scan timeline."""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db_session, get_nosql_store
from app.db.models import CreditLedger, Merchant, Shipment
from app.db.nosql import NoSQLScanStore
from app.schemas.parcel import CreditLedgerEntryOut, ParcelDetailResponse, ScanEventOut

router = APIRouter(prefix="/parcels", tags=["parcels"])


@router.get("/{parcel_id}", response_model=ParcelDetailResponse)
def get_parcel_detail(
    parcel_id: str,
    session: Session = Depends(get_db_session),
    nosql_store: NoSQLScanStore = Depends(get_nosql_store),
) -> ParcelDetailResponse:
    """Look up a parcel by ID with ordered NoSQL timeline and SQL credit history."""
    row = session.execute(
        select(Shipment, Merchant.name)
        .join(Merchant, Shipment.merchant_id == Merchant.merchant_id)
        .where(Shipment.parcel_id == parcel_id)
    ).one_or_none()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Parcel not found")

    shipment, merchant_name = row
    scans = nosql_store.get_parcel_timeline(parcel_id)
    ledger_rows = list(
        session.execute(
            select(CreditLedger)
            .where(CreditLedger.parcel_id == parcel_id)
            .order_by(CreditLedger.id.asc())
        ).scalars()
    )

    return ParcelDetailResponse(
        parcel_id=shipment.parcel_id,
        merchant_id=shipment.merchant_id,
        merchant_name=merchant_name,
        promised_at=shipment.promised_at,
        actual_delivered_at=shipment.actual_delivered_at,
        delivery_event_id=shipment.delivery_event_id,
        shipping_fee_paise=shipment.shipping_fee_paise,
        current_status=shipment.current_status,
        net_credit_paise=shipment.net_credit_paise,
        timeline=[
            ScanEventOut(
                event_id=s.event_id,
                parcel_id=s.parcel_id,
                kind=s.kind,
                occurred_at=s.occurred_at,
                device_id=s.device_id,
                metadata=s.metadata,
                batch_id=s.batch_id,
                filename=s.filename,
                line_number=s.line_number,
            )
            for s in scans
        ],
        credit_history=[CreditLedgerEntryOut.model_validate(entry) for entry in ledger_rows],
    )
