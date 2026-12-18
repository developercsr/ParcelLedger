"""Parcel timeline reconstruction and late-delivery credit calculation."""

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal

from app.db.nosql import StoredScanDocument

TWO_HOURS_SECONDS = 2 * 3600
TWENTY_FOUR_HOURS_SECONDS = 24 * 3600


@dataclass(frozen=True)
class ParcelReconstructedState:
    """Derived delivery status and target credit computed from NoSQL scan history."""

    current_status: str
    actual_delivered_at: datetime | None
    delivery_event_id: str | None
    target_credit_paise: int


def ensure_utc(dt: datetime) -> datetime:
    """Normalize a datetime to UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def calculate_credit_paise(shipping_fee_paise: int, delay_seconds: int) -> int:
    """Compute late-delivery credit in integer paise using ROUND_HALF_UP.

    - Early, on time, or up to and including 2 hours late: 0%
    - More than 2 hours, up to and including 24 hours late: 10%
    - More than 24 hours late: 25%
    """
    if delay_seconds <= TWO_HOURS_SECONDS:
        return 0
    rate = Decimal("0.10") if delay_seconds <= TWENTY_FOUR_HOURS_SECONDS else Decimal("0.25")
    raw = Decimal(shipping_fee_paise) * rate
    return int(raw.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def reconstruct_parcel_state(
    scans: list[StoredScanDocument],
    *,
    promised_at: datetime,
    shipping_fee_paise: int,
) -> ParcelReconstructedState:
    """Reconstruct parcel status, earliest delivery time, and target credit.

    Scans are ordered by (occurred_at_epoch, event_id). The earliest DELIVERED scan
    determines delivery time even if subsequent scans arrive later.
    """
    if not scans:
        return ParcelReconstructedState(
            current_status="PENDING",
            actual_delivered_at=None,
            delivery_event_id=None,
            target_credit_paise=0,
        )

    ordered = sorted(scans, key=lambda s: (s.occurred_at_epoch, s.event_id))
    earliest_delivered = next((s for s in ordered if s.kind == "DELIVERED"), None)

    if earliest_delivered is None:
        return ParcelReconstructedState(
            current_status=ordered[-1].kind,
            actual_delivered_at=None,
            delivery_event_id=None,
            target_credit_paise=0,
        )

    promised_utc = ensure_utc(promised_at)
    promised_epoch = int(promised_utc.timestamp())
    delay_seconds = earliest_delivered.occurred_at_epoch - promised_epoch
    target_credit = calculate_credit_paise(shipping_fee_paise, delay_seconds)
    actual_dt = datetime.fromtimestamp(earliest_delivered.occurred_at_epoch, tz=UTC)

    return ParcelReconstructedState(
        current_status="DELIVERED",
        actual_delivered_at=actual_dt,
        delivery_event_id=earliest_delivered.event_id,
        target_credit_paise=target_credit,
    )
