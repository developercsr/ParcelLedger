# Benchmark — v1.0

<details open>
<summary><strong>Menu &amp; Navigation</strong></summary>

- [Version &amp; Date](#version--date)
- [Environment](#environment)
- [Architecture &amp; Dataset Scale](#architecture--dataset-scale)
- [Results &amp; Timings](#results--timings)
- [Changelog](./CHANGELOG.md)
- [Results &amp; Observations](./results_and_observations.md)
- [Testing Manual](./testing_manual.md)
- [Project README](./README.md)

</details>

---

## Version & Date
- **Version**: `v1.0` (`APP_VERSION=0.1.0`), `2026-12-18`
- **Feature & Schema Notes**: See [CHANGELOG.md](./CHANGELOG.md) for endpoints, UI views, DB tables, scripts, and known issues.

---

## Environment
- **OS**: Windows 11 (`Windows-11-10.0.26200-SP0`, 64-bit)
- **Python**: `3.13.12`
- **PostgreSQL**: `18.6` (`x86_64-windows`, 64-bit)
- **MongoDB**: `9.0.8`

---

## Architecture & Dataset Scale
- **Chunked Worker**: Streams `.json`/`.jsonl` batches in `5,000`-row bounded chunks (`BATCH_CHUNK_SIZE=5000`).
- **Concurrency & Recovery**: Cross-process PostgreSQL advisory lock (`pg_try_advisory_lock`) serializes worker execution without double-counting.
- **NoSQL Indexing & Bulk I/O**: MongoDB `parcelLedger.scans` uses `_id` (`event_id`) for `$in` deduplication, `insert_many(..., ordered=False)`, and `ix_scans_parcel_timeline` for sorted timeline reads.
- **Upload Execution**: `POST /api/v1/batches/upload` uses synchronous `wait_for_batch` until completion.
- **Dataset Scale (`be/tests_2/generate_synthetic_data.py`)**: `100` merchants, `100,000` parcels, `1,000,000` base JSONL (`940k` valid, `50k` dup, `10k` rej), and `10,000` follow-up JSONL (`9k` valid on `1k` parcels, `900` dup, `100` rej).

---

## Results & Timings
*(Pulled strictly from [results_and_observations.md](./results_and_observations.md).)*

| Workload | Rows | Elapsed Time | Throughput | Observed Notes |
| --- | ---: | --- | --- | --- |
| Small fixture batches (`tests_1`) | `4`–`20` | `~0.20s` / batch | — | Isolated SQLite + `InMemoryNoSQLScanStore` |
| Live DB follow-up batch (`10k`) | `10,000` | *Not separately recorded* | *Not separately recorded* | Run live benchmark cleanly to capture |
| Live DB base batch (`1M`) | `1,000,000` | `~170s` | `~5,882 rows/s` | Memory stayed bounded; advisory lock & dedup held |
| Parcel & report queries | — | `~3–4s` | — | Indexed PostgreSQL ledger + MongoDB timeline reads |

- **Main Bottleneck Noted**: Holding the HTTP upload open via synchronous `wait_for_batch` keeps the request thread blocked for the full `~170s` on `1M`-row uploads.
