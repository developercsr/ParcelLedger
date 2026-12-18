# Parcel Ledger — Data Model & Storage Architecture

<details open>
<summary><strong>Menu &amp; Navigation</strong></summary>

- [1. Relational Data Model (PostgreSQL)](#1-relational-data-model-postgresql)
- [2. Dual-Store Flow &amp; Ownership](#2-dual-store-flow--ownership)
- [3. MongoDB Document Schema &amp; Indexes](#3-mongodb-document-schema--indexes)
- [4. Crash &amp; Recovery Guarantees](#4-crash--recovery-guarantees)
- [Project README](./README.md)
- [User Manual](./user_manual.md)
- [Testing Manual](./testing_manual.md)
- [Results &amp; Observations](./results_and_observations.md)
- [Benchmark](./benchmark.md)
- [Changelog](./CHANGELOG.md)

</details>

---

## 1. Relational Data Model (PostgreSQL)

```mermaid
erDiagram
    merchants {
        varchar64 merchant_id PK
        varchar200 name
        timestamptz created_at
    }

    shipments {
        varchar64 parcel_id PK
        varchar64 merchant_id FK
        timestamptz promised_at
        integer shipping_fee_paise
        varchar32 current_status
        timestamptz actual_delivered_at
        varchar128 delivery_event_id
        integer net_credit_paise
        timestamptz updated_at
    }

    batches {
        varchar128 batch_id PK
        integer submission_seq
        text input_path
        varchar64 manifest_hash
        text file_list_json
        varchar32 status
        integer total_rows
        integer processed_rows
        integer accepted_count
        integer duplicate_count
        integer rejected_count
        integer last_completed_file_idx
        integer last_completed_line
        text error_message
        timestamptz created_at
        timestamptz started_at
        timestamptz completed_at
        float elapsed_seconds
    }

    batch_rejections {
        integer id PK
        varchar128 batch_id FK
        varchar255 filename
        integer line_number
        varchar128 event_id
        varchar64 parcel_id
        varchar64 reason
        text detail
        timestamptz created_at
    }

    batch_affected_parcels {
        varchar128 batch_id PK
        varchar64 parcel_id PK
    }

    credit_ledger {
        integer id PK
        varchar64 parcel_id FK
        varchar64 merchant_id FK
        varchar128 batch_id FK
        varchar128 delivery_event_id
        integer amount_paise
        timestamptz created_at
    }

    merchants ||--o{ shipments : "owns"
    merchants ||--o{ credit_ledger : "receives"
    shipments ||--o{ credit_ledger : "adjusts"
    batches ||--o{ batch_rejections : "logs"
    batches ||--o{ batch_affected_parcels : "tracks"
    shipments ||--o{ batch_affected_parcels : "affected_in"
    batches ||--o{ credit_ledger : "posts"
```

---

## 2. Dual-Store Flow & Ownership

```mermaid
flowchart LR
    Upload["JSON / JSONL Upload"] --> Worker["BatchWorker (PostgreSQL Advisory Lock)"]
    Worker -->|"1. Validate & Check Parcels"| PG[(PostgreSQL parcelLedger)]
    Worker -->|"2. Deduplicate & Bulk Insert Scans"| MDB[(MongoDB parcelLedger.scans)]
    Worker -->|"3. Checkpoint + Rejections + Affected"| PG
    MDB -->|"4. Ordered Parcel Timelines"| Worker
    Worker -->|"5. Append-Only Credit Deltas"| PG
```

| Fact / Entity | Owner Store | Purpose |
| --- | --- | --- |
| Merchants & shipments (`promised_at`, fees) | PostgreSQL | Seeded source of truth & FK integrity |
| Batch status, checkpoints & `manifest_hash` | PostgreSQL | Serialized progress, replay & conflict checks |
| Rejected rows (`batch_rejections`) | PostgreSQL | Audit log keyed by `(batch_id, filename, line_number)` |
| Accepted raw scans & device `metadata` | MongoDB (`scans`) | Ordered timeline history without schema rigidity |
| Derived status & `credit_ledger` entries | PostgreSQL | Append-only financial deltas (`amount_paise != 0`) |

---

## 3. MongoDB Document Schema & Indexes

Collection: `parcelLedger.scans`

- **Document fields**: `_id` (`event_id`), `event_id`, `parcel_id`, `kind`, `occurred_at`, `occurred_at_epoch`, `device_id`, `metadata`, `content_hash`, `batch_id`, `filename`, `line_number`.
- **Primary index (`_id`)**: Unique `event_id` lookup for O(1) `$in` batch deduplication and conflict detection (`content_hash`).
- **Timeline index (`ix_scans_parcel_timeline`)**: Compound `(parcel_id ASC, occurred_at_epoch ASC, event_id ASC)` for sorted parcel timeline retrieval.

---

## 4. Crash & Recovery Guarantees
- **Chunk Checkpoints**: Each `5,000`-row chunk writes scans to MongoDB first, then atomically commits rejections, `batch_affected_parcels`, counts, and `(last_completed_file_idx, last_completed_line)` to PostgreSQL.
- **NoSQL Duplicate Safety**: Re-running an interrupted chunk hits `_id` duplicate-key protection in MongoDB (`ordered=False` ignoring code `11000`).
- **Reconciliation Idempotency**: PostgreSQL `credit_ledger` enforces `UNIQUE(batch_id, parcel_id)` so retries after `SCANS_STORED` never double-post financial adjustments.
