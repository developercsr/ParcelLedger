# Parcel Ledger

<details open>
<summary><strong>Menu &amp; Navigation</strong></summary>

- [Overview](#overview)
- [Documentation](#documentation)
- [Project Structure](#project-structure)

</details>

---

> **Note:** With each new version, new features will be added and the manuals/documentation will be updated accordingly.

## Overview
Full-stack parcel tracking and late-delivery merchant credit system built with **FastAPI**, **PostgreSQL**, **MongoDB**, and a static **HTML / CSS / JS** UI:
1. **Batch Monitor** — Upload `.json` / `.jsonl` files, view progress, elapsed time, and outcomes, inspect errors, and retry incomplete jobs.
2. **Parcel Search** — Inspect ordered NoSQL scan timelines, milestone progress, and SQL credit history by parcel ID.
3. **Merchant Report** — Calculate per-merchant credits, reversals, and net change with parcel drill-down.

## Documentation
- [**User Manual**](./user_manual.md) — Requirements, PostgreSQL/MongoDB & `.env` setup, Alembic migrations, and startup
- [**Data Model**](./data_model.md) — PostgreSQL ER diagram, MongoDB `scans` schema, store ownership, and recovery flow
- [**Testing Manual**](./testing_manual.md) — Step-by-step instructions to run `tests_1` and `tests_2`
- [**Results & Observations**](./results_and_observations.md) — Observed timings and outcomes for `tests_1` and `tests_2`
- [**Benchmark Summary**](./benchmark.md) — Performance environment, speed-relevant architecture, and `v1.0` / `v2.0` timings
- [**Changelog**](./CHANGELOG.md) — Full `v2.0` & `v1.0` feature lists, API endpoints, database schema, tooling, and known issues
- [**Fixture Test Details**](./be/fixtures/TEST_RESULTS.md) — Exact per-batch counts and parcel/ledger expectations for `test001.json`–`test005.json`

## Project Structure
- [`be/`](./be/) — FastAPI backend, streaming worker, Alembic migrations, `.env.example`, `fixtures/`, `tests_1/`, and `tests_2/`
- [`fe/`](./fe/) — Static UI (`index.html`, `styles.css`, `app.js`)
- [`data_model.md`](./data_model.md) — Dual-database ER diagram, indexes, and recovery design
- [`CHANGELOG.md`](./CHANGELOG.md) — Versioned release history, features, schema, and known issues
