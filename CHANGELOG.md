# Changelog

<details open>
<summary><strong>Menu &amp; Navigation</strong></summary>

- [v1.0 (`APP_VERSION=0.1.0`) — 2026-12-18](#v10-app_version010--2026-12-18)
  - [Added](#added)
  - [Changed](#changed)
  - [Known Issues](#known-issues)
- [Benchmark](./benchmark.md)
- [Results &amp; Observations](./results_and_observations.md)
- [Data Model](./data_model.md)
- [User Manual](./user_manual.md)
- [Testing Manual](./testing_manual.md)
- [Project README](./README.md)

</details>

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
