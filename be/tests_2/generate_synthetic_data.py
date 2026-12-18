"""Deterministic full-scale synthetic DB seeder & JSONL generator (`tests_2`).

Generates:
- 100 merchants (M-001..M-100) and 100,000 parcels (P-000001..P-100000) in PostgreSQL
- Base batch (1,000,000 rows: 940,000 valid unique, 50,000 duplicates, 10,000 rejects)
- Follow-up batch (10,000 rows: 9,000 valid unique on 1,000 parcels, 900 duplicates, 100 rejects)
"""

import argparse
import json
import os
import random
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

if not Path("app").is_dir() and Path("../app").is_dir():
    os.chdir("..")
if "." not in sys.path:
    sys.path.insert(0, ".")

from app.config import get_settings
from app.db.models import Merchant, Shipment, utc_now
from app.db.sql import (
    build_sql_engine,
    execute_insert_ignore,
    init_sql_schema,
    make_session_factory,
)

BASE_PROMISED = datetime(2026, 6, 1, 10, 0, 0, tzinfo=UTC)
WRITE_BUFFER_LINES = 10000
SQL_SEED_BATCH = 5000


def _fmt_utc(dt: datetime, *, plus_zero: bool = False) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S+00:00" if plus_zero else "%Y-%m-%dT%H:%M:%SZ")


def _parcel_spec(idx: int) -> tuple[str, str, datetime, int]:
    """Return deterministic (parcel_id, merchant_id, promised_at, shipping_fee_paise)."""
    parcel_id = f"P-{idx:06d}"
    merchant_id = f"M-{((idx - 1) % 100) + 1:03d}"
    promised_at = BASE_PROMISED + timedelta(hours=(idx % 240))
    fee = 5000 + ((idx * 137) % 95001)
    return parcel_id, merchant_id, promised_at, fee


def seed_synthetic_db(
    *,
    num_merchants: int,
    num_parcels: int,
) -> None:
    """Seed PostgreSQL merchants and shipments tables idempotently in bounded batches."""
    settings = get_settings()
    engine = build_sql_engine(settings.sql_database_url)
    init_sql_schema(engine)
    session_factory = make_session_factory(engine)
    now = utc_now()

    try:
        with session_factory() as session:
            merchant_rows = [
                {"merchant_id": f"M-{m:03d}", "name": f"Merchant {m:03d}", "created_at": now}
                for m in range(1, num_merchants + 1)
            ]
            execute_insert_ignore(session, Merchant, merchant_rows, ["merchant_id"])

            shipment_batch: list[dict[str, Any]] = []
            for idx in range(1, num_parcels + 1):
                pid, mid, promised_at, fee = _parcel_spec(idx)
                shipment_batch.append(
                    {
                        "parcel_id": pid,
                        "merchant_id": mid,
                        "promised_at": promised_at,
                        "shipping_fee_paise": fee,
                        "current_status": "PENDING",
                        "actual_delivered_at": None,
                        "delivery_event_id": None,
                        "net_credit_paise": 0,
                        "updated_at": now,
                    }
                )
                if len(shipment_batch) >= SQL_SEED_BATCH:
                    execute_insert_ignore(session, Shipment, shipment_batch, ["parcel_id"])
                    shipment_batch.clear()

            if shipment_batch:
                execute_insert_ignore(session, Shipment, shipment_batch, ["parcel_id"])

            session.commit()
    finally:
        engine.dispose()


def _reordered_event_line(event: dict[str, Any], *, plus_zero: bool) -> str:
    """Serialize an identical event with reversed key order and optional +00:00 normalization."""
    meta = event["metadata"]
    rev_meta = {k: meta[k] for k in reversed(list(meta.keys()))}
    if "geo" in rev_meta and isinstance(rev_meta["geo"], dict):
        geo = rev_meta["geo"]
        rev_meta["geo"] = {k: geo[k] for k in reversed(list(geo.keys()))}

    occ = event["occurred_at"]
    if plus_zero and isinstance(occ, str) and occ.endswith("Z"):
        occ = occ[:-1] + "+00:00"

    reordered = {
        "metadata": rev_meta,
        "device_id": event["device_id"],
        "occurred_at": occ,
        "kind": event["kind"],
        "parcel_id": event["parcel_id"],
        "event_id": event["event_id"],
    }
    return json.dumps(reordered, separators=(",", ":"))


def _make_reject_line(kind_idx: int, seq: int) -> str:
    """Generate deterministic malformed / invalid lines across all 5 rejection types."""
    bucket = kind_idx % 5
    if bucket == 0:
        return f'{{"event_id":"EV-REJ-{seq}","parcel_id":"P-000001","broken":'
    if bucket == 1:
        return json.dumps(
            {
                "event_id": f"EV-REJ-{seq}",
                "parcel_id": "P-UNKNOWN-999999",
                "kind": "PICKED_UP",
                "occurred_at": "2026-06-01T10:00:00Z",
                "device_id": "DEV-REJ",
                "metadata": {"case": "unknown_parcel"},
            },
            separators=(",", ":"),
        )
    if bucket == 2:
        return json.dumps(
            {
                "event_id": f"EV-REJ-{seq}",
                "parcel_id": "P-000001",
                "kind": "RETURNED_TO_HUB",
                "occurred_at": "2026-06-01T10:00:00Z",
                "device_id": "DEV-REJ",
                "metadata": {"case": "unsupported_scan_type"},
            },
            separators=(",", ":"),
        )
    if bucket == 3:
        return json.dumps(
            {
                "event_id": f"EV-REJ-{seq}",
                "parcel_id": "P-000001",
                "kind": "PICKED_UP",
                "occurred_at": "2026-06-01T10:00:00",
                "device_id": "DEV-REJ",
                "metadata": {"case": "invalid_timestamp"},
            },
            separators=(",", ":"),
        )
    return json.dumps(
        {
            "event_id": f"EV-REJ-{seq}",
            "parcel_id": "P-000001",
            "kind": "PICKED_UP",
            "device_id": "DEV-REJ",
            "metadata": {"case": "missing_occurred_at"},
        },
        separators=(",", ":"),
    )


def _flush_lines(fh: Any, buf: list[str]) -> None:
    if buf:
        fh.write("\n".join(buf) + "\n")
        buf.clear()


def generate_base_batch_jsonl(
    *,
    out_path: Path,
    num_parcels: int,
    valid_count: int,
    dup_count: int,
    reject_count: int,
    seed: int,
) -> list[dict[str, Any]]:
    """Stream the 1,000,000-line (at scale=1.0) base batch file and return sample dup targets."""
    rng = random.Random(seed)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    long_history_parcels = min(50, num_parcels)
    long_history_events = min(valid_count, long_history_parcels * 50)
    sample_events: list[dict[str, Any]] = []
    max_samples = max(dup_count, 2000)

    # Emit DELIVERED first for long-history parcels so subsequent scans test out-of-order rules
    buf: list[str] = []
    with open(out_path, "w", encoding="utf-8", newline="\n") as fh:
        for i in range(1, valid_count + 1):
            if i <= long_history_events:
                p_idx = ((i - 1) % long_history_parcels) + 1
                hop = (i - 1) // long_history_parcels
            else:
                p_idx = ((i - 1) % num_parcels) + 1
                hop = (i - 1) // num_parcels

            pid, _, promised_at, _ = _parcel_spec(p_idx)
            # Pick kind & offset to hit >24h (25%), >2h..24h (10%), failed attempts, and out-of-order
            mod = i % 7
            if mod == 1:
                kind, dt = "PICKED_UP", promised_at - timedelta(hours=1)
            elif mod in (2, 3):
                kind, dt = "IN_TRANSIT", promised_at + timedelta(minutes=30 * (hop + 1))
            elif mod == 4:
                kind, dt = "DELIVERY_FAILED", promised_at + timedelta(hours=3)
            elif mod == 5:
                kind, dt = "DELIVERED", promised_at + timedelta(hours=25)
            elif mod == 6:
                kind, dt = "DELIVERED", promised_at + timedelta(hours=5)
            else:
                # Out-of-order post-delivery IN_TRANSIT that must not reopen DELIVERED status
                kind, dt = "IN_TRANSIT", promised_at + timedelta(hours=30)

            event = {
                "event_id": f"EV-{i:08d}",
                "parcel_id": pid,
                "kind": kind,
                "occurred_at": _fmt_utc(dt),
                "device_id": f"DEV-{((p_idx - 1) % 250) + 1:03d}",
                "metadata": {
                    "fw": "3.2.1",
                    "geo": {"lat": 12.9 + (p_idx % 10) * 0.01, "lng": 77.5 + (p_idx % 10) * 0.01},
                    "seq": hop + 1,
                    "custom_tag": f"hub-{(p_idx % 8) + 1}",
                },
            }
            if len(sample_events) < max_samples:
                sample_events.append(event)

            buf.append(json.dumps(event, separators=(",", ":")))
            if len(buf) >= WRITE_BUFFER_LINES:
                _flush_lines(fh, buf)

        for d in range(dup_count):
            src = sample_events[d % len(sample_events)]
            buf.append(_reordered_event_line(src, plus_zero=(d % 2 == 0)))
            if len(buf) >= WRITE_BUFFER_LINES:
                _flush_lines(fh, buf)

        for r in range(1, reject_count + 1):
            buf.append(_make_reject_line(r - 1, r))
            if len(buf) >= WRITE_BUFFER_LINES:
                _flush_lines(fh, buf)

        _flush_lines(fh, buf)

    _ = rng
    return sample_events


def generate_followup_batch_jsonl(
    *,
    out_path: Path,
    base_samples: list[dict[str, Any]],
    num_followup_parcels: int,
    valid_count: int,
    dup_count: int,
    reject_count: int,
    ev_start: int,
) -> None:
    """Stream the 10,000-line (at scale=1.0) follow-up file with credit reversals & conflicts."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    followup_samples: list[dict[str, Any]] = []
    buf: list[str] = []

    with open(out_path, "w", encoding="utf-8", newline="\n") as fh:
        for i in range(1, valid_count + 1):
            p_idx = ((i - 1) % num_followup_parcels) + 1
            pid, _, promised_at, _ = _parcel_spec(p_idx)
            # First 2 scans per parcel include earlier DELIVERED (+3h -> 10% and +1h -> 0%) reversing prior credits
            cycle = i % 9
            if cycle == 1:
                kind, dt = "DELIVERED", promised_at + timedelta(hours=3)
            elif cycle == 2:
                kind, dt = "DELIVERED", promised_at + timedelta(hours=1)
            elif cycle in (3, 4, 5, 6):
                kind, dt = "IN_TRANSIT", promised_at + timedelta(hours=2, minutes=i % 45)
            else:
                kind, dt = "DELIVERY_FAILED", promised_at + timedelta(minutes=20)

            event = {
                "event_id": f"EV-{ev_start + i:08d}",
                "parcel_id": pid,
                "kind": kind,
                "occurred_at": _fmt_utc(dt),
                "device_id": f"DEV-FU-{((p_idx - 1) % 50) + 1:02d}",
                "metadata": {
                    "followup": True,
                    "nested": {"attempt": (i // num_followup_parcels) + 1},
                },
            }
            if len(followup_samples) < max(dup_count, 500):
                followup_samples.append(event)

            buf.append(json.dumps(event, separators=(",", ":")))
            if len(buf) >= WRITE_BUFFER_LINES:
                _flush_lines(fh, buf)

        # Mix cross-batch duplicates (from base batch) and within-batch duplicates
        cross_dups = dup_count // 2
        for d in range(cross_dups):
            src = base_samples[d % len(base_samples)]
            buf.append(_reordered_event_line(src, plus_zero=False))
        for d in range(dup_count - cross_dups):
            src = followup_samples[d % len(followup_samples)]
            buf.append(_reordered_event_line(src, plus_zero=True))
        _flush_lines(fh, buf)

        # Half conflicts reusing base event_ids with changed content, half invalid records
        conflicts = reject_count // 2
        for c in range(conflicts):
            src = dict(base_samples[c % len(base_samples)])
            src["device_id"] = "DEV-CONFLICT"
            src["metadata"] = {"tampered": True}
            buf.append(json.dumps(src, separators=(",", ":")))
        for r in range(1, reject_count - conflicts + 1):
            buf.append(_make_reject_line(r - 1, 900000 + r))
        _flush_lines(fh, buf)


def run_generator(
    *,
    scale: float = 1.0,
    seed: int = 42,
    out_dir: Path = Path("tests_2"),
    skip_db: bool = False,
) -> tuple[Path, Path]:
    """Seed PostgreSQL merchants/parcels (unless skipped) and generate base + follow-up JSONL."""
    t0 = time.perf_counter()
    num_merchants = 100
    num_parcels = max(1, round(100_000 * scale))
    num_followup_parcels = max(1, min(num_parcels, round(1_000 * scale)))

    base_valid = max(1, round(940_000 * scale))
    base_dups = round(50_000 * scale)
    base_rejs = round(10_000 * scale)

    fu_valid = max(1, round(9_000 * scale))
    fu_dups = round(900 * scale)
    fu_rejs = round(100 * scale)

    if not skip_db:
        seed_synthetic_db(num_merchants=num_merchants, num_parcels=num_parcels)

    base_path = out_dir / "j1_1m.jsonl"
    followup_path = out_dir / "j2_10k.jsonl"

    base_samples = generate_base_batch_jsonl(
        out_path=base_path,
        num_parcels=num_parcels,
        valid_count=base_valid,
        dup_count=base_dups,
        reject_count=base_rejs,
        seed=seed,
    )
    generate_followup_batch_jsonl(
        out_path=followup_path,
        base_samples=base_samples,
        num_followup_parcels=num_followup_parcels,
        valid_count=fu_valid,
        dup_count=fu_dups,
        reject_count=fu_rejs,
        ev_start=base_valid,
    )
    elapsed = time.perf_counter() - t0
    print(
        f"Generated merchants={num_merchants if not skip_db else 0} parcels={num_parcels if not skip_db else 0} "
        f"| {base_path} ({base_valid + base_dups + base_rejs} rows) "
        f"| {followup_path} ({fu_valid + fu_dups + fu_rejs} rows) in {elapsed:.2f}s"
    )
    return base_path, followup_path


def main() -> None:
    """CLI entrypoint for tests_2 synthetic data generator."""
    parser = argparse.ArgumentParser(description="Parcel Ledger full-scale synthetic data generator")
    parser.add_argument("--scale", type=float, default=1.0, help="Dataset scale (1.0 = 100k parcels, 1M rows)")
    parser.add_argument("--seed", type=int, default=42, help="Deterministic PRNG seed")
    parser.add_argument("--out-dir", type=Path, default=Path("tests_2"), help="Output directory for JSONL files")
    parser.add_argument("--skip-db", action="store_true", help="Only write JSONL files without seeding PostgreSQL")
    args = parser.parse_args()

    run_generator(
        scale=args.scale,
        seed=args.seed,
        out_dir=args.out_dir,
        skip_db=args.skip_db,
    )


if __name__ == "__main__":
    main()
