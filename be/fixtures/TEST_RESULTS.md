# Parcel Ledger — Ordered Test Fixtures & Expected Results

Upload the fixture `.json` files in **strict sequential order (`test001.json` → `test005.json`)** using the **Batch Monitor** tab (or `POST /api/v1/batches/upload`).

---

## Prerequisite: Seeded Fixture Merchants & Parcels (`seed_fixtures.sql`)

All fixture parcels use promised timestamp `2026-06-01T10:00:00Z` and start in `PENDING` (`0` net credit):

| Parcel ID | Merchant | Fee (paise / ₹) | Purpose Covered |
| --- | --- | --- | --- |
| `P-FIX-001` | `M-FIX-01` | `20000` (₹200.00) | PDF worked example (`Failed` → `+₹50` → `Dup` → `-₹30` → `-₹20` → `₹0`) |
| `P-FIX-002` | `M-FIX-01` | `10000` (₹100.00) | Exact `+2h 00m 00s` delay boundary (`0%`), later historical failed scan |
| `P-FIX-003` | `M-FIX-01` | `10000` (₹100.00) | `+2h 00m 01s` boundary (`10%` = ₹10.00), later delivery scan ignored |
| `P-FIX-004` | `M-FIX-01` | `10000` (₹100.00) | Exact `+24h 00m 00s` boundary (`10%` = ₹10.00), late `PICKED_UP` scan |
| `P-FIX-005` | `M-FIX-02` | `10000` (₹100.00) | `+24h 00m 01s` (`25%` = ₹25.00), later superseded by `+2h` delivery (`-₹25`) |
| `P-FIX-006` | `M-FIX-02` | `105` (₹1.05) | Half-up rounding (`10%` of `105` = `10.5` → `11` paise) & missing intermediate scans (`None`) |
| `P-FIX-007` | `M-FIX-02` | `20000` (₹200.00) | Same-timestamp `event_id` tie-breaker (`EV-FIX-07-A` < `EV-FIX-07-B`), later earlier delivery reversal |
| `P-FIX-008` | `M-FIX-02` | `30000` (₹300.00) | Undelivered multi-scan journey (`PICKED_UP` → `DELIVERY_FAILED` → `IN_TRANSIT`), delivered in `test003` |
| `P-FIX-009` | `M-FIX-03` | `50000` (₹500.00) | Early delivery (`0%`) + subsequent `DELIVERY_FAILED` does not reopen delivery |
| `P-FIX-010` | `M-FIX-03` | `40000` (₹400.00) | Zero scans across all batches (`PENDING`, `0` credit, all journey times `None`) |

> Note: Run [seed_fixtures.sql](./seed_fixtures.sql) against `parcelLedger` if testing on a fresh database.

---

## Upload Order & Expected Results

### 1. Upload `test001.json` (Base Valid Run, Thresholds, Rounding & Tie-Breaker)
- **Batch Monitor Counts**:
  - `total_rows`: `20`
  - `accepted_count`: `20`
  - `duplicate_count`: `0`
  - `rejected_count`: `0`
  - `rejection_breakdown`: `{}`
  - `status`: `COMPLETED` (`100.0%`)
- **Credit Ledger Entries Written (`5` entries, batch net `+₹95.11` / `+9511` paise)**:
  - `P-FIX-003`: `+₹10.00` (`+1000` paise) — `EV-FIX-03-DL` (`2h 00m 01s` late → `10%`)
  - `P-FIX-004`: `+₹10.00` (`+1000` paise) — `EV-FIX-04-DL` (`24h 00m 00s` late → `10%`)
  - `P-FIX-005`: `+₹25.00` (`+2500` paise) — `EV-FIX-05-DL` (`24h 00m 01s` late → `25%`)
  - `P-FIX-006`: `+₹0.11` (`+11` paise) — `EV-FIX-06-DL` (`10%` of `105` paise rounded half-up)
  - `P-FIX-007`: `+₹50.00` (`+5000` paise) — `EV-FIX-07-A` (wins same-second tie over `EV-FIX-07-B`, `25%`)
- **Notable Parcel States After Step 1**:
  - `P-FIX-001`: status `DELIVERY_FAILED`, net credit `₹0.00`, `Delivered` journey time `None`
  - `P-FIX-002`: status `DELIVERED`, net credit `₹0.00` (`2h 00m 00s` exact boundary → `0%`)
  - `P-FIX-006`: status `DELIVERED`, `Picked Up` and `In Transit` milestone times show `None`
  - `P-FIX-008`: status `IN_TRANSIT` (latest non-delivery scan), net credit `₹0.00`, `Delivered` shows `None`
  - `P-FIX-009`: status `DELIVERED`, determining event `EV-FIX-09-DL` (later `EV-FIX-09-LATEFAIL` stays in timeline without reopening delivery)

---

### 2. Upload `test002.json` (Cross-Batch & Within-Batch Duplicates + Worked Example Batch B)
- **What it tests**:
  - `4` cross-batch duplicates (including reordered JSON keys, reordered nested metadata keys, and `+00:00` vs `Z` normalized timestamp on `EV-FIX-02-DL`)
  - `1` within-file duplicate (`EV-FIX-08-TR2` repeated with reordered keys)
  - Worked example Batch B (`EV-FIX-01-DEL-25H` delivering `P-FIX-001` 25h late)
  - Subsequent `IN_TRANSIT` scans arriving on already-delivered parcels (`P-FIX-003`, `P-FIX-006`)
- **Batch Monitor Counts**:
  - `total_rows`: `10`
  - `accepted_count`: `5`
  - `duplicate_count`: `5`
  - `rejected_count`: `0`
  - `rejection_breakdown`: `{}`
- **Credit Ledger Entries Written (`1` entry, batch net `+₹50.00` / `+5000` paise)**:
  - `P-FIX-001`: `+₹50.00` (`+5000` paise) — `EV-FIX-01-DEL-25H` (`25h` late → `25%`)
- **Parcel Check**:
  - `P-FIX-001`: status `DELIVERED`, net credit `₹50.00` (`5000` paise)

---

### 3. Upload `test003.json` (Late Earlier Deliveries, Reversals & Worked Example C + D)
- **What it tests**:
  - Duplicate of `EV-FIX-01-DEL-25H` (Worked Example Batch C → `0` ledger change)
  - Earlier `DELIVERED` scans arriving late (`P-FIX-001` at `+5h`, `P-FIX-007` at `+5h`, `P-FIX-005` at `+2h`) triggering negative credit reversals
  - Out-of-order historical `PICKED_UP` / `DELIVERY_FAILED` / `IN_TRANSIT` scans filling previously missing (`None`) milestone times
  - Delayed delivery of previously undelivered `P-FIX-008` (`+28h` → `25%`)
- **Batch Monitor Counts**:
  - `total_rows`: `10`
  - `accepted_count`: `9`
  - `duplicate_count`: `1`
  - `rejected_count`: `0`
  - `rejection_breakdown`: `{}`
- **Credit Ledger Entries Written (`4` entries, positive `+₹75.00`, reversals `-₹85.00`, net `-₹10.00`)**:
  - `P-FIX-001`: `-₹30.00` (`-3000` paise) — `EV-FIX-01-DEL-5H` (`5000` → `2000` paise; Worked Example D)
  - `P-FIX-005`: `-₹25.00` (`-2500` paise) — `EV-FIX-05-EARLY-DL` (`2500` → `0` paise full reversal)
  - `P-FIX-007`: `-₹30.00` (`-3000` paise) — `EV-FIX-07-EARLY-DL` (`5000` → `2000` paise)
  - `P-FIX-008`: `+₹75.00` (`+7500` paise) — `EV-FIX-08-DEL` (`0` → `7500` paise)

---

### 4. Upload `test004.json` (Validation Rejections & Conflicting Event IDs)
- **What it tests**: All validation failures (`missing_field`, `invalid_field`, `unsupported_scan_type`, `invalid_timestamp`, `invalid_metadata`, `invalid_record`, `unknown_parcel`), cross-batch `conflicting_event_id`, within-batch `conflicting_event_id`, and continuing past rejections to accept valid row `EV-FIX-04-EXTRA-TR`.
- **Batch Monitor Counts**:
  - `total_rows`: `10`
  - `accepted_count`: `1`
  - `duplicate_count`: `0`
  - `rejected_count`: `9`
  - `rejection_breakdown`:
    - `conflicting_event_id`: `2`
    - `invalid_field`: `1`
    - `invalid_metadata`: `1`
    - `invalid_record`: `1`
    - `invalid_timestamp`: `1`
    - `missing_field`: `1`
    - `unknown_parcel`: `1`
    - `unsupported_scan_type`: `1`
- **Credit Ledger Entries Written**: None (`0` entries; `EV-FIX-04-EXTRA-TR` is an intermediate `IN_TRANSIT` scan on an already-delivered parcel).

---

### 5. Upload `test005.json` (Worked Example Batch E Final Reversal & Zero-Delta Skip)
- **What it tests**:
  - `P-FIX-001` receives `EV-FIX-01-DEL-2H` (`+2h 00m 00s` → `0%`), reversing the remaining `₹20.00` down to **`₹0.00`**.
  - `P-FIX-003` receives a **later** `DELIVERED` scan (`16:00Z`) that is ignored for delivery time & skips writing a `0` ledger entry.
  - Cross-batch duplicate of `EV-FIX-01-DEL-5H` + within-batch conflicting `EV-FIX-01-DEL-2H`.
- **Batch Monitor Counts**:
  - `total_rows`: `4`
  - `accepted_count`: `2`
  - `duplicate_count`: `1`
  - `rejected_count`: `1`
  - `rejection_breakdown`: `{ "conflicting_event_id": 1 }`
- **Credit Ledger Entries Written (`1` entry, net `-₹20.00` / `-2000` paise)**:
  - `P-FIX-001`: `-₹20.00` (`-2000` paise) — `EV-FIX-01-DEL-2H` (`2000` → `0` paise)

---

## Final Expected State After `test001.json` → `test005.json`

### Final Parcel States (`Parcel Search` Tab)

| Parcel ID | Merchant | Status | Determining Delivery Event | Actual Delivery (UTC) | Net Credit | Accepted Scans |
| --- | --- | --- | --- | --- | --- | --- |
| `P-FIX-001` | `M-FIX-01` | `DELIVERED` | `EV-FIX-01-DEL-2H` | `2026-06-01T12:00:00Z` | `₹0.00` (`0`) | `4` |
| `P-FIX-002` | `M-FIX-01` | `DELIVERED` | `EV-FIX-02-DL` | `2026-06-01T12:00:00Z` | `₹0.00` (`0`) | `4` |
| `P-FIX-003` | `M-FIX-01` | `DELIVERED` | `EV-FIX-03-DL` | `2026-06-01T12:00:01Z` | `₹10.00` (`1000`) | `5` |
| `P-FIX-004` | `M-FIX-01` | `DELIVERED` | `EV-FIX-04-DL` | `2026-06-02T10:00:00Z` | `₹10.00` (`1000`) | `4` |
| `P-FIX-005` | `M-FIX-02` | `DELIVERED` | `EV-FIX-05-EARLY-DL` | `2026-06-01T12:00:00Z` | `₹0.00` (`0`) | `4` |
| `P-FIX-006` | `M-FIX-02` | `DELIVERED` | `EV-FIX-06-DL` | `2026-06-01T15:00:00Z` | `₹0.11` (`11`) | `2` |
| `P-FIX-007` | `M-FIX-02` | `DELIVERED` | `EV-FIX-07-EARLY-DL` | `2026-06-01T15:00:00Z` | `₹20.00` (`2000`) | `5` |
| `P-FIX-008` | `M-FIX-02` | `DELIVERED` | `EV-FIX-08-DEL` | `2026-06-02T14:00:00Z` | `₹75.00` (`7500`) | `5` |
| `P-FIX-009` | `M-FIX-03` | `DELIVERED` | `EV-FIX-09-DL` | `2026-06-01T09:30:00Z` | `₹0.00` (`0`) | `4` |
| `P-FIX-010` | `M-FIX-03` | `PENDING` | `None` | `None` | `₹0.00` (`0`) | `0` |

### Final Merchant Report Totals (`Merchant Report` Tab)

| Merchant ID | Positive Credits | Reversals | Net Change | Ledger Entries |
| --- | --- | --- | --- | --- |
| `M-FIX-01` | `+₹70.00` (`7000`p) | `-₹50.00` (`-5000`p) | `+₹20.00` (`2000`p) | `5` |
| `M-FIX-02` | `+₹150.11` (`15011`p) | `-₹55.00` (`-5500`p) | `+₹95.11` (`9511`p) | `6` |
| `M-FIX-03` | `₹0.00` (`0`p) | `₹0.00` (`0`p) | `₹0.00` (`0`p) | `0` |

---

## Optional Replay & Conflict Checks (Via API / UI Batch ID)
1. **Idempotent Replay**: Re-upload `test001.json` with the exact same `Batch ID` used in Step 1 → returns the exact original counts (`20 / 20 / 0 / 0`) without creating duplicate scans or ledger entries.
2. **Changed Input Conflict**: Upload `test002.json` reusing `test001`'s `Batch ID` → returns `409 Conflict` because `manifest_hash` differs.
