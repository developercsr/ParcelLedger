# Changelog

<details open>
<summary><strong>Menu &amp; Navigation</strong></summary>

- [v2.0 (`APP_VERSION=0.2.0`) — 2026-12-19](#v20-app_version020--2026-12-19)
  - [Added](#added)
  - [Changed](#changed)
  - [Performance](#performance)
- [v1.0 (`APP_VERSION=0.1.0`) — 2026-12-18](#v10-app_version010--2026-12-18)
- [Benchmark](./benchmark.md)
- [Results &amp; Observations](./results_and_observations.md)
- [Data Model](./data_model.md)
- [User Manual](./user_manual.md)
- [Testing Manual](./testing_manual.md)
- [Project README](./README.md)

</details>

---

## v2.0 (`APP_VERSION=0.2.0`) — 2026-12-19

### Added
- **Conditional `multiprocessing.Pool` Ingestion (`be/app/services/processor.py`)**: Uses Python's standard `multiprocessing.get_context("spawn").Pool` when `total_rows > chunk_size` (2–4 workers bounded by `workers * 2` in-flight chunks) while keeping smaller batches (`total_rows <= chunk_size`) in normal single-process execution.
- **Optimistic MongoDB Bulk Writes (`be/app/db/nosql.py`)**: Added `put_scans_optimistic()` to insert unique-in-chunk scan documents directly via `insert_many(..., ordered=False, bypass_document_validation=True)` and fetch `get_event_entries_batch()` only for colliding `_id`s on `BulkWriteError` (code `11000`).
- **PostgreSQL Bulk SQL Helpers (`be/app/db/sql.py`)**: Added `in_str_filter` (`= ANY` array probes), `set_local_async_commit` (`SET LOCAL synchronous_commit = off` on intermediate checkpoints), and `bulk_update_shipments` (`UPDATE shipments ... FROM unnest(...)`).
- **Per-Batch Bounded SQL Caches (`be/app/services/processor.py`)**: Cached `known_valid_parcels`, `known_invalid_parcels`, and `recorded_affected_parcels` (`MAX_PARCEL_CACHE_SIZE = 250_000`) within each batch run.
- **Tests & Documentation**: Added `test_multiprocessing_triggered_above_chunk_size` in `be/tests_1/test_recovery_and_formats.py` (`15 passed`), `InMemoryNoSQLScanStore.put_scans_optimistic` in `be/tests_1/conftest.py`, benchmark comparison screenshot ([`assets/v2_benchmark_comparison.jpg`](./assets/v2_benchmark_comparison.jpg)), and [`DB_Optimizations_Report.pdf`](./DB_Optimizations_Report.pdf).

### Changed
- **MongoDB Storage & Timeline Reads (`be/app/db/nosql.py`)**: Stored `content_hash` as raw 32-byte BSON binary (`bytes`, backward-compatible with legacy hex strings), enabled `WriteConcern(w=1, j=False)`, and replaced server-side `$in` multi-key `.sort(...)` in `get_parcel_timelines_batch` with cursor `batch_size(10000)` + per-parcel Python sorting.
- **Credit Reconciliation (`be/app/services/processor.py`)**: Merged `prev_sums` and `already_posted` `credit_ledger` queries into a single aggregate query and skipped unchanged `shipments` rows before `bulk_update_shipments`.
- **Frontend Header (`fe/index.html`, `fe/app.js`, `fe/styles.css`)**: Removed the editable `API` URL input bar from the shared header across all tabs while keeping `http://127.0.0.1:8000/api/v1` configured in `app.js`.
- **Version Bump**: Updated `APP_VERSION` / `app_version` from `0.1.0` (`v1.0`) to `0.2.0` (`v2.0`) in `be/.env`, `be/.env.example`, `be/app/config.py`, and docs.

### Performance
- Reduced `1,000,000`-row JSON/JSONL batch processing time to **`89.62s`** (`~11,158 rows/s`, ~33% of prior `~270s` / ~39.5% of the `226.70s` unoptimized baseline — down from `226.70s` unoptimized and `174.51s` multiprocessing-only).

---

## v1.0 (`APP_VERSION=0.1.0`) — 2026-12-18

### Added
- **API Endpoints (`be/`)**:
  - `GET /` — Root liveness ping returning `{"ping": "pong"}`
  - `GET /api/v1/health` — PostgreSQL and MongoDB connectivity check
  - `POST /api/v1/batches/upload` — Multi-file `.json` / `.jsonl` / `.ndjson` upload waiting until completion
  - `GET /api/v1/batches` — List processed batches with progress, counts, and `rejection_breakdown`
  - `GET /api/v1/batches/{batch_id}/errors` — Paginated rejected-row lookup with reason filter
  - `POST /api/v1/batches/{batch_id}/retry` — Checkpoint-resumable retry for incomplete or failed batches
  - `GET /api/v1/parcels/{parcel_id}` — Ordered MongoDB scan timeline and SQL credit history lookup
  - `GET /api/v1/merchants/report` — Per-merchant positive credits, reversals, net change, and parcel drill-down
- **Frontend UI (`fe/`)**:
  - Static HTML/CSS/JS three-tab UI (`index.html`, `styles.css`, `app.js`)
  - **Batch Monitor**: Multi-file queue/dropzone, processing result summary card, rejected-row inspector, and retry controls
  - **Parcel Search**: Shipment milestone progress journey (`None` for missing scan timestamps), ordered scan timeline, and SQL credit history
  - **Merchant Report**: Required-merchant credit report with optional batch filter and parcel drill-down
- **Database & Storage**:
  - PostgreSQL (`parcelLedger`) managed via SQLAlchemy and Alembic (`0001_initial_schema`): `merchants`, `shipments`, append-only `credit_ledger`, `batches`, `batch_rejections`, and `batch_affected_parcels`
  - MongoDB (`parcelLedger.scans`) keyed by `event_id` with `ix_scans_parcel_timeline` compound index
  - Relative `./uploads` directory for staged batch manifests
- **Worker, Scripts, Testing & Tooling**:
  - Bounded `5,000`-row chunk worker, PostgreSQL cross-process advisory lock, SQL checkpoint recovery, and fast shutdown
  - Fixtures in `be/fixtures/`: `seed_fixtures.sql` (`3` merchants, `10` shipments), `test001.json`–`test005.json`, and `TEST_RESULTS.md`
  - Isolated automated suite in `be/tests_1/` (`14` `pytest` tests using SQLite and `InMemoryNoSQLScanStore`)
  - Full-scale generator in `be/tests_2/generate_synthetic_data.py` (`100` merchants, `100,000` parcels, `1,000,000` base + `10,000` follow-up JSONL)
  - Tooling configured in `be/`: `ruff`, `mypy`, `pytest`, `uvicorn`, and `alembic`
- **Documentation**: `README.md`, `CHANGELOG.md`, `data_model.md`, `user_manual.md`, `testing_manual.md`, `results_and_observations.md`, and `benchmark.md`

### Changed
- Consolidated batch submission onto `POST /api/v1/batches/upload` (removed path submission, duplicate `/base-scans/upload`, `GET /batches/{batch_id}`, and duplicate `/ping`)
- Trimmed `BatchResponse` to omit `processed_rows` and internal columns (`submission_seq`, `input_path`, `manifest_hash`, lifecycle timestamps)
- Enforced required `merchant_id` validation on `GET /api/v1/merchants/report`
- Switched backend/test directory resolution to relative paths and made `HOST`, `PORT`, and `LOG_LEVEL` required settings in `.env`

### Known Issues
- Synchronous `wait_for_batch` on `POST /api/v1/batches/upload` blocks the HTTP request thread until worker completion (`~170s` on `1M` rows)
- Legacy `processed_rows` column remains in PostgreSQL `batches` schema while omitted from API responses
