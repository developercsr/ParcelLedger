# Parcel Ledger — Test Results & Observations

<details open>
<summary><strong>Menu &amp; Navigation</strong></summary>

- [1. `tests_1` — Isolated Unit &amp; Fixture Suite](#1-tests_1--isolated-unit--fixture-suite)
- [2. `tests_2` — Full-Scale Live Database Workload](#2-tests_2--full-scale-live-database-workload)
- [Testing Manual](./testing_manual.md)
- [Fixture Expected Details](./be/fixtures/TEST_RESULTS.md)
- [Data Model](./data_model.md)
- [User Manual](./user_manual.md)
- [Benchmark](./benchmark.md)
- [Changelog](./CHANGELOG.md)
- [Project README](./README.md)

</details>

---

## 1. `tests_1` — Isolated Unit & Fixture Suite

### What Was Tested
- **Storage mode**: Static per-test SQLite file + `InMemoryNoSQLScanStore` (no live PostgreSQL/MongoDB required).
- **Coverage**: Credit delay thresholds (`2h`/`24h`), `ROUND_HALF_UP` paise rounding, same-second tie-breaking, non-reopening post-delivery scans, JSON array + JSONL validation, checkpoint crash recovery, multi-file upload ordering, replay/conflict (`409`), and all `fixtures/` (`seed_fixtures.sql`, `test001.json`–`test005.json`).

### Results & Observations
- **Pass rate**: `14 passed` (`5` in `test_credits_and_validation.py`, `5` in `test_fixtures_comparison.py`, `4` in `test_recovery_and_formats.py`).
- **Processing time**: **`~0.20s` per batch** (`~2.0–2.5s` for the entire `pytest tests_1` run).
- **Takeaway**: Deterministic counts, `rejection_breakdown`, parcel timelines, and merchant ledger balances matched [TEST_RESULTS.md](./be/fixtures/TEST_RESULTS.md) across every step.

---

## 2. `tests_2` — Full-Scale Live Database Workload

### What Was Tested
- **Storage mode**: Live PostgreSQL (`parcelLedger`) + live MongoDB (`parcelLedger.scans`) via `be/tests_2/generate_synthetic_data.py`.
- **Workload scale**: `100` merchants (`M-001`–`M-100`), `100,000` parcels (`P-000001`–`P-100000`), `1,000,000` base rows (`940k` valid unique, `50k` duplicates, `10k` rejects), and `10,000` follow-up rows (`9k` valid on `1k` parcels, `900` duplicates, `100` rejects including conflicts).

### Results & Observations
- **1M row batch processing time**: **`~170 seconds`** end-to-end (`5,000`-row streaming chunks, batched SQL `IN` lookups, MongoDB `$in` deduplication, unordered `insert_many`, and affected-parcel ledger reconciliation).
- **Data retrieval time**: **`~3–4 seconds`** for parcel timeline and merchant credit ledger report queries (`ix_scans_parcel_timeline` and SQL ledger indexes).
- **Key behaviors observed**:
  - Memory stayed bounded during `1M`-row streaming ingestion.
  - Cross-process PostgreSQL advisory lock prevented concurrent workers from double-counting batch rows.
  - Reordered JSON keys were correctly caught as duplicates; late earlier deliveries produced exact signed reversals (`-₹`) without duplicating ledger entries.
