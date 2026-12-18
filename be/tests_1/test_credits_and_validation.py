"""Unit tests for credit rules, threshold boundaries, rounding, and scan validation."""

from datetime import UTC, datetime

from app.db.nosql import StoredScanDocument
from app.services.credits import calculate_credit_paise, reconstruct_parcel_state
from app.services.validation import (
    ParsedScan,
    RejectionRecord,
    validate_parsed_obj,
    validate_raw_line,
)

PROMISED = datetime(2026, 6, 1, 10, 0, 0, tzinfo=UTC)


def _scan(
    event_id: str,
    kind: str,
    ts: str,
    parcel_id: str = "P-1",
    device_id: str = "DEV-1",
) -> StoredScanDocument:
    epoch = int(datetime.fromisoformat(ts).timestamp())
    return StoredScanDocument(
        event_id=event_id,
        parcel_id=parcel_id,
        kind=kind,
        occurred_at=ts,
        occurred_at_epoch=epoch,
        device_id=device_id,
        metadata={"ok": True},
        batch_id="B-1",
        filename="f.json",
        line_number=1,
    )


def test_credit_threshold_boundaries() -> None:
    """Verify exact 2h and 24h delay thresholds and zero credit for early/on-time."""
    fee = 10000  # ₹100.00
    assert calculate_credit_paise(fee, -300) == 0
    assert calculate_credit_paise(fee, 0) == 0
    assert calculate_credit_paise(fee, 7200) == 0  # exactly 2h late -> 0%
    assert calculate_credit_paise(fee, 7201) == 1000  # 2h 00m 01s -> 10%
    assert calculate_credit_paise(fee, 86400) == 1000  # exactly 24h late -> 10%
    assert calculate_credit_paise(fee, 86401) == 2500  # 24h 00m 01s -> 25%


def test_credit_round_half_up() -> None:
    """Verify ROUND_HALF_UP rounding to nearest integer paise."""
    # 10% of 105 = 10.5 -> 11 (not banker's round 10)
    assert calculate_credit_paise(105, 7201) == 11
    # 25% of 102 = 25.5 -> 26 (not banker's round 26, 25% of 106 = 26.5 -> 27)
    assert calculate_credit_paise(106, 86401) == 27
    assert calculate_credit_paise(101, 86401) == 25


def test_reconstruct_tie_breaker_and_no_reopen() -> None:
    """Verify ascending event_id tie-breaking and that post-delivery scans do not reopen."""
    scans = [
        _scan("EV-Z-FAIL", "DELIVERY_FAILED", "2026-06-02T18:00:00Z"),
        _scan("EV-B", "DELIVERED", "2026-06-01T15:00:00Z"),
        _scan("EV-A", "DELIVERED", "2026-06-01T15:00:00Z"),
    ]
    state = reconstruct_parcel_state(scans, promised_at=PROMISED, shipping_fee_paise=20000)
    assert state.current_status == "DELIVERED"
    assert state.delivery_event_id == "EV-A"
    assert state.target_credit_paise == 2000  # +5h -> 10%


def test_reconstruct_pending_and_undelivered_latest_status() -> None:
    """Parcels without DELIVERED use latest scan status or PENDING with zero credit."""
    empty = reconstruct_parcel_state([], promised_at=PROMISED, shipping_fee_paise=20000)
    assert empty.current_status == "PENDING"
    assert empty.delivery_event_id is None
    assert empty.target_credit_paise == 0

    undel = reconstruct_parcel_state(
        [
            _scan("EV-2", "DELIVERY_FAILED", "2026-06-01T12:00:00Z"),
            _scan("EV-1", "PICKED_UP", "2026-06-01T08:00:00Z"),
        ],
        promised_at=PROMISED,
        shipping_fee_paise=20000,
    )
    assert undel.current_status == "DELIVERY_FAILED"
    assert undel.delivery_event_id is None
    assert undel.target_credit_paise == 0


def test_validation_key_order_normalization_and_rejections() -> None:
    """Verify canonical key-order hashing, metadata preservation, and rejection reasons."""
    raw_a = (
        '{"event_id":"E1","parcel_id":"P1","kind":"PICKED_UP",'
        '"occurred_at":"2026-06-01T10:00:00Z","device_id":"D1","metadata":{"b":2,"a":1}}'
    )
    raw_b = (
        '{"metadata":{"a":1,"b":2},"device_id":"D1","occurred_at":"2026-06-01T10:00:00+00:00",'
        '"kind":"PICKED_UP","parcel_id":"P1","event_id":"E1"}'
    )
    parsed_a = validate_raw_line(raw_a, filename="a.jsonl", line_number=1)
    parsed_b = validate_raw_line(raw_b, filename="b.jsonl", line_number=1)
    assert isinstance(parsed_a, ParsedScan)
    assert isinstance(parsed_b, ParsedScan)
    assert parsed_a.content_hash == parsed_b.content_hash

    assert isinstance(
        validate_raw_line("{bad", filename="f", line_number=1), RejectionRecord
    )
    bad_ts = validate_parsed_obj(
        {
            "event_id": "E2",
            "parcel_id": "P1",
            "kind": "PICKED_UP",
            "occurred_at": "2026-06-01T10:00:00.123Z",
            "device_id": "D1",
            "metadata": {},
        },
        filename="f",
        line_number=2,
    )
    assert isinstance(bad_ts, RejectionRecord) and bad_ts.reason == "invalid_timestamp"
