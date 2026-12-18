"""Automated fixture test cases using fixtures/test001.json..test005.json."""

from fastapi.testclient import TestClient

from tests_1.conftest import FIXTURES_DIR


def _upload_fixture(api_client: TestClient, filename: str, *, batch_id: str) -> dict:
    fpath = FIXTURES_DIR / filename
    with open(fpath, "rb") as fh:
        resp = api_client.post(
            "/api/v1/batches/upload",
            files=[("files", (filename, fh, "application/json"))],
            data={"batch_id": batch_id},
        )
    assert resp.status_code == 200, f"{filename} failed: {resp.status_code} {resp.text}"
    return resp.json()


def test_step1_boundaries_rounding_tie_breaker_and_no_reopen(api_client: TestClient) -> None:
    """Upload test001.json and verify boundaries, half-up rounding, and tie-breaking."""
    b1 = _upload_fixture(api_client, "test001.json", batch_id="fix-001")
    # Result: 20 total, 20 accepted, 0 dup, 0 rej | Net ledger: +₹95.11 (+9511 paise)
    assert (b1["total_rows"], b1["accepted_count"], b1["duplicate_count"], b1["rejected_count"]) == (
        20,
        20,
        0,
        0,
    )
    assert b1["status"] == "COMPLETED" and b1["progress_percent"] == 100.0
    assert "processed_rows" not in b1

    # Exact delay thresholds: +2h00m00s -> 0%, +2h00m01s -> 10%, +24h00m00s -> 10%, +24h00m01s -> 25%
    assert api_client.get("/api/v1/parcels/P-FIX-002").json()["net_credit_paise"] == 0
    assert api_client.get("/api/v1/parcels/P-FIX-003").json()["net_credit_paise"] == 1000
    assert api_client.get("/api/v1/parcels/P-FIX-004").json()["net_credit_paise"] == 1000
    assert api_client.get("/api/v1/parcels/P-FIX-005").json()["net_credit_paise"] == 2500

    # Half-up rounding: 10% of 105 paise = 10.5 -> 11 paise; missing intermediate scans allowed
    p6 = api_client.get("/api/v1/parcels/P-FIX-006").json()
    assert p6["net_credit_paise"] == 11 and len(p6["timeline"]) == 1

    # Tie-breaker: EV-FIX-07-A < EV-FIX-07-B at same timestamp -> +5000 paise
    p7 = api_client.get("/api/v1/parcels/P-FIX-007").json()
    assert p7["delivery_event_id"] == "EV-FIX-07-A" and p7["net_credit_paise"] == 5000

    # Worked example Step A (DELIVERY_FAILED -> 0p), undelivered IN_TRANSIT, post-delivery scan
    assert api_client.get("/api/v1/parcels/P-FIX-001").json()["current_status"] == "DELIVERY_FAILED"
    assert api_client.get("/api/v1/parcels/P-FIX-008").json()["current_status"] == "IN_TRANSIT"
    p9 = api_client.get("/api/v1/parcels/P-FIX-009").json()
    assert p9["current_status"] == "DELIVERED" and p9["delivery_event_id"] == "EV-FIX-09-DL"
    assert api_client.get("/api/v1/parcels/P-FIX-010").json()["current_status"] == "PENDING"


def test_step2_cross_and_intra_duplicates_and_worked_example_b(api_client: TestClient) -> None:
    """Upload test001 -> test002 and verify duplicate handling plus Worked Example B (+₹50)."""
    _upload_fixture(api_client, "test001.json", batch_id="fix-001")
    # Result: 20 total, 20 accepted, 0 dup, 0 rej | P-FIX-001: DELIVERY_FAILED (0p)

    b2 = _upload_fixture(api_client, "test002.json", batch_id="fix-002")
    # Result: 10 total, 5 accepted, 5 dup (4 cross-batch + 1 within-file), 0 rej | +5000p on P-FIX-001
    assert (b2["total_rows"], b2["accepted_count"], b2["duplicate_count"], b2["rejected_count"]) == (
        10,
        5,
        5,
        0,
    )

    p1 = api_client.get("/api/v1/parcels/P-FIX-001").json()
    assert p1["current_status"] == "DELIVERED"
    assert p1["delivery_event_id"] == "EV-FIX-01-DEL-25H"
    assert p1["net_credit_paise"] == 5000

    # Subsequent IN_TRANSIT on P-FIX-006 stays visible without reopening delivery
    p6 = api_client.get("/api/v1/parcels/P-FIX-006").json()
    assert p6["current_status"] == "DELIVERED" and len(p6["timeline"]) == 2


def test_step3_late_earlier_deliveries_and_credit_reversals(api_client: TestClient) -> None:
    """Upload test001 -> test003 and verify reversals on earlier deliveries arriving late."""
    _upload_fixture(api_client, "test001.json", batch_id="fix-001")
    # Result: 20 accepted, 0 dup, 0 rej | P-FIX-005=+2500p, P-FIX-007=+5000p

    _upload_fixture(api_client, "test002.json", batch_id="fix-002")
    # Result: 5 accepted, 5 dup, 0 rej | P-FIX-001=+5000p (Worked Example B)

    b3 = _upload_fixture(api_client, "test003.json", batch_id="fix-003")
    # Result: 9 accepted, 1 dup (Batch C), 0 rej | Reversals: P-FIX-001 -3000, P-FIX-005 -2500, P-FIX-007 -3000 | +7500 P-FIX-008
    assert (b3["total_rows"], b3["accepted_count"], b3["duplicate_count"], b3["rejected_count"]) == (
        10,
        9,
        1,
        0,
    )

    assert api_client.get("/api/v1/parcels/P-FIX-001").json()["net_credit_paise"] == 2000
    assert api_client.get("/api/v1/parcels/P-FIX-005").json()["net_credit_paise"] == 0
    p7 = api_client.get("/api/v1/parcels/P-FIX-007").json()
    assert p7["delivery_event_id"] == "EV-FIX-07-EARLY-DL" and p7["net_credit_paise"] == 2000
    p8 = api_client.get("/api/v1/parcels/P-FIX-008").json()
    assert p8["current_status"] == "DELIVERED" and p8["net_credit_paise"] == 7500


def test_step4_all_rejection_reasons_and_error_filters(api_client: TestClient) -> None:
    """Upload test001 -> test004 and inspect all rejection breakdown reasons & filters."""
    _upload_fixture(api_client, "test001.json", batch_id="fix-001")
    # Result: 20 accepted, 0 dup, 0 rej

    _upload_fixture(api_client, "test002.json", batch_id="fix-002")
    # Result: 5 accepted, 5 dup, 0 rej

    _upload_fixture(api_client, "test003.json", batch_id="fix-003")
    # Result: 9 accepted, 1 dup, 0 rej

    b4 = _upload_fixture(api_client, "test004.json", batch_id="fix-004")
    # Result: 10 total, 1 accepted (EV-FIX-04-EXTRA-TR), 0 dup, 9 rej across 8 rejection reasons
    assert (b4["total_rows"], b4["accepted_count"], b4["duplicate_count"], b4["rejected_count"]) == (
        10,
        1,
        0,
        9,
    )
    assert b4["rejection_breakdown"] == {
        "conflicting_event_id": 2,
        "invalid_field": 1,
        "invalid_metadata": 1,
        "invalid_record": 1,
        "invalid_timestamp": 1,
        "missing_field": 1,
        "unknown_parcel": 1,
        "unsupported_scan_type": 1,
    }

    errs_all = api_client.get("/api/v1/batches/fix-004/errors?limit=50").json()
    assert errs_all["total"] == 9 and len(errs_all["items"]) == 9
    errs_conflict = api_client.get(
        "/api/v1/batches/fix-004/errors?reason=conflicting_event_id"
    ).json()
    assert errs_conflict["total"] == 2
    p4_events = [
        s["event_id"] for s in api_client.get("/api/v1/parcels/P-FIX-004").json()["timeline"]
    ]
    assert p4_events == [
        "EV-FIX-04-PK-LATE",
        "EV-FIX-04-TR",
        "EV-FIX-04-EXTRA-TR",
        "EV-FIX-04-DL",
    ]


def test_step5_full_sequence_worked_example_replay_and_conflict(api_client: TestClient) -> None:
    """Run complete test001..test005 sequence and verify final parcels, merchant reports, replay, and 409."""
    _upload_fixture(api_client, "test001.json", batch_id="fix-001")
    # Result: 20 acc, 0 dup, 0 rej | P-FIX-001=0p
    _upload_fixture(api_client, "test002.json", batch_id="fix-002")
    # Result: 5 acc, 5 dup, 0 rej | P-FIX-001=+5000p
    _upload_fixture(api_client, "test003.json", batch_id="fix-003")
    # Result: 9 acc, 1 dup, 0 rej | P-FIX-001=-3000p (net 2000p)
    _upload_fixture(api_client, "test004.json", batch_id="fix-004")
    # Result: 1 acc, 0 dup, 9 rej | P-FIX-001 unchanged (net 2000p)

    b5 = _upload_fixture(api_client, "test005.json", batch_id="fix-005")
    # Result: 4 total, 2 acc, 1 dup, 1 rej (conflicting_event_id) | P-FIX-001=-2000p (net 0p), P-FIX-003 skipped zero delta
    assert (b5["total_rows"], b5["accepted_count"], b5["duplicate_count"], b5["rejected_count"]) == (
        4,
        2,
        1,
        1,
    )
    assert b5["rejection_breakdown"] == {"conflicting_event_id": 1}

    # Verify final state of all 10 fixture parcels (P-FIX-001..P-FIX-010)
    expected_parcels = {
        "P-FIX-001": ("DELIVERED", "EV-FIX-01-DEL-2H", 0, 4),
        "P-FIX-002": ("DELIVERED", "EV-FIX-02-DL", 0, 4),
        "P-FIX-003": ("DELIVERED", "EV-FIX-03-DL", 1000, 5),
        "P-FIX-004": ("DELIVERED", "EV-FIX-04-DL", 1000, 4),
        "P-FIX-005": ("DELIVERED", "EV-FIX-05-EARLY-DL", 0, 4),
        "P-FIX-006": ("DELIVERED", "EV-FIX-06-DL", 11, 2),
        "P-FIX-007": ("DELIVERED", "EV-FIX-07-EARLY-DL", 2000, 5),
        "P-FIX-008": ("DELIVERED", "EV-FIX-08-DEL", 7500, 5),
        "P-FIX-009": ("DELIVERED", "EV-FIX-09-DL", 0, 4),
        "P-FIX-010": ("PENDING", None, 0, 0),
    }
    for pid, (status_exp, del_ev, net_exp, scan_cnt) in expected_parcels.items():
        pdata = api_client.get(f"/api/v1/parcels/{pid}").json()
        assert (
            pdata["current_status"],
            pdata["delivery_event_id"],
            pdata["net_credit_paise"],
            len(pdata["timeline"]),
        ) == (status_exp, del_ev, net_exp, scan_cnt)

    # Verify final Merchant Credit Reports (overall & batch-filtered)
    expected_merchants = {
        "M-FIX-01": (7000, -5000, 2000, 5),
        "M-FIX-02": (15011, -5500, 9511, 6),
        "M-FIX-03": (0, 0, 0, 0),
    }
    for mid, (pos_exp, rev_exp, net_exp, entries_exp) in expected_merchants.items():
        mdata = api_client.get(f"/api/v1/merchants/report?merchant_id={mid}").json()
        assert (
            mdata["positive_credits_paise"],
            mdata["reversals_paise"],
            mdata["net_change_paise"],
            mdata["total_entries"],
        ) == (pos_exp, rev_exp, net_exp, entries_exp)

    m1_b5 = api_client.get("/api/v1/merchants/report?merchant_id=M-FIX-01&batch_id=fix-005").json()
    assert m1_b5["net_change_paise"] == -2000 and m1_b5["total_entries"] == 1

    # Replay identical test001 under fix-001 -> exact original counts, no ledger duplicates
    replay = _upload_fixture(api_client, "test001.json", batch_id="fix-001")
    # Result (replay): 20 acc, 0 dup, 0 rej | M-FIX-01 net stays 2000p
    assert replay["accepted_count"] == 20 and replay["duplicate_count"] == 0
    assert api_client.get("/api/v1/merchants/report?merchant_id=M-FIX-01").json()["net_change_paise"] == 2000

    # Different file under existing fix-001 batch_id -> 409 Conflict
    with open(FIXTURES_DIR / "test002.json", "rb") as fh:
        conflict = api_client.post(
            "/api/v1/batches/upload",
            files=[("files", ("test002.json", fh, "application/json"))],
            data={"batch_id": "fix-001"},
        )
    # Result (conflict): HTTP 409 Conflict
    assert conflict.status_code == 409
