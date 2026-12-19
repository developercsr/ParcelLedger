# Benchmark — v1.0 & v2.0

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
- **Current Version**: `v2.0` (`APP_VERSION=0.2.0`), `2026-12-19`
- **Previous Version**: `v1.0` (`APP_VERSION=0.1.0`), `2026-12-18`
- **Feature, Optimization & Schema Notes**: See [CHANGELOG.md](./CHANGELOG.md) and [DB_Optimizations_Report.pdf](./DB_Optimizations_Report.pdf).

---

## Environment
- **OS**: Windows 11 (`Windows-11-10.0.26200-SP0`, 64-bit)
- **Python**: `3.13.12`
- **PostgreSQL**: `18.6` (`x86_64-windows`, 64-bit)
- **MongoDB**: `9.0.8`

---

## Architecture & Dataset Scale
- **Chunked & Conditional Multiprocessing Worker (`v2.0`)**: Streams `.json`/`.jsonl` batches in `5,000`-row bounded chunks (`BATCH_CHUNK_SIZE=5000`); batches with `total_rows > chunk_size` spawn `multiprocessing.Pool` (`2`–`4` workers) for parallel chunk validation/hashing while smaller batches run in normal single-process mode.
- **PostgreSQL Optimizations (`v2.0`)**: Single-statement `UPDATE shipments ... FROM unnest(...)` bulk updates skipping unchanged rows, `= ANY(:ids)` array filters, bounded per-batch caches (`250,000` IDs) for parcel checks and `batch_affected_parcels`, merged `credit_ledger` reconciliation aggregation, and `SET LOCAL synchronous_commit = off` on intermediate checkpoints.
- **MongoDB Optimizations (`v2.0`)**: `put_scans_optimistic` skips `_id` pre-reads on fresh inserts (fetching colliding `_id`s only on `BulkWriteError` `11000`), stores 32-byte binary `content_hash`, sets `WriteConcern(w=1, j=False)`, and sorts per-parcel reconciliation timelines in Python instead of blocking multi-key server `$in` sorts.
- **Concurrency & Upload**: Cross-process PostgreSQL advisory lock (`pg_try_advisory_lock`) serializes worker execution; `POST /api/v1/batches/upload` uses synchronous `wait_for_batch` until completion.
- **Dataset Scale (`be/tests_2/generate_synthetic_data.py`)**: `100` merchants, `100,000` parcels, `1,000,000` base JSONL (`940k` valid, `50k` dup, `10k` rej), and `10,000` follow-up JSONL (`9k` valid on `1k` parcels, `900` dup, `100` rej).

---

## Results & Timings
*(Pulled strictly from [results_and_observations.md](./results_and_observations.md) and live `1M`-row UI comparison runs.)*

| Version / Run | Workload | Rows | Elapsed Time | Throughput | Observed Notes |
| --- | --- | ---: | --- | --- | --- |
| `v1.0` (`tests_1`) | Small fixture batches | `4`–`20` | `~0.20s` / batch | — | Isolated SQLite + `InMemoryNoSQLScanStore` (`15 passed` in `v2.0`) |
| `v1.0` | Live DB base batch (`1M`) | `1,000,000` | `~170s` | `~5,882 rows/s` | Initial baseline |
| `v2.0` Run 1 (`batch-d85e53bd727a`) | `1M` without optimization or multiprocessing | `1,000,000` | **`226.70s`** | `~4,411 rows/s` | `940,000` accepted, `50,000` dup, `10,000` rej |
| `v2.0` Run 2 (`batch-9fa5b526e19d`) | `1M` with multiprocessing only | `1,000,000` | **`174.51s`** | `~5,730 rows/s` | `multiprocessing.Pool` CPU parsing/hashing speedup |
| `v2.0` Run 3 (`batch-9ad44e7d8790`) | `1M` with multiprocessing + DB optimizations | `1,000,000` | **`89.62s`** (`89.619s`) | **`~11,158 rows/s`** | **~60.5% faster** vs `226.70s` (~33% of prior ~270s runs / ~2.53x speedup) |
| `v1.0` / `v2.0` | Parcel & report queries | — | `~3–4s` | — | Indexed PostgreSQL ledger + MongoDB timeline reads |

### Live 1M-Row Benchmark Comparison (`v2.0`)
- **Bottom row (`batch-d85e53bd727a` — `226.70s`)**: Baseline without DB optimizations and without multiprocessing.
- **Middle row (`batch-9fa5b526e19d` — `174.51s`)**: Multiprocessing enabled only.
- **Top row (`batch-9ad44e7d8790` — `89.62s` / `89.619s`)**: Full `v2.0` with multiprocessing + PostgreSQL & MongoDB optimizations.

![1M Row Benchmark Progression: Baseline vs Multiprocessing vs Full DB Optimization](./assets/v2_benchmark_comparison.jpg)

- **Main Bottleneck Noted**: Holding `POST /api/v1/batches/upload` open via synchronous `wait_for_batch` still blocks the HTTP request thread for `~89.6s` on `1M`-row uploads (reduced from `~170s`–`226.7s` in `v1.0`).
