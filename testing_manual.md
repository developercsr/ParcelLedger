# Parcel Ledger — Testing Manual

<details open>
<summary><strong>Menu &amp; Navigation</strong></summary>

- [1. `tests_1` — Quick Automated &amp; Fixture Suite](#1-tests_1--quick-automated--fixture-suite)
- [2. `tests_2` — Full-Scale Live Database Testing](#2-tests_2--full-scale-live-database-testing)
- [Results &amp; Observations](./results_and_observations.md)
- [Fixture Test Details](./be/fixtures/TEST_RESULTS.md)
- [Data Model](./data_model.md)
- [User Manual](./user_manual.md)
- [Benchmark](./benchmark.md)
- [Changelog](./CHANGELOG.md)
- [Project README](./README.md)

</details>

---

## 1. `tests_1` — Quick Automated & Fixture Suite

### Prerequisite (If Testing Fixtures Against Live DBs)
1. Apply Alembic migrations (`be/`):
```powershell
alembic upgrade head
```
2. Seed fixture merchants & shipments in PostgreSQL (`3` merchants `M-FIX-01`–`M-FIX-03`, `10` shipments `P-FIX-001`–`P-FIX-010`):
```powershell
psql -U <username> -h localhost -d parcelLedger -f fixtures/seed_fixtures.sql
```
3. Ensure MongoDB database & collection exist (`mongosh`):
```javascript
use parcelLedger
db.createCollection("scans")
```

### Run Automated Tests (`be/`)
Runs completely offline using isolated SQLite + `InMemoryNoSQLScanStore` across all `be/fixtures/` files:
```powershell
pytest tests_1
```
- **Expected summary**: `14 passed` (see timings and breakdown in [`results_and_observations.md`](./results_and_observations.md#1-tests_1--isolated-unit--fixture-suite)).
- **Manual fixture uploads**: Upload `be/fixtures/test001.json` → `test005.json` in **Batch Monitor** and verify outputs against [`be/fixtures/TEST_RESULTS.md`](./be/fixtures/TEST_RESULTS.md).

---

## 2. `tests_2` — Full-Scale Live Database Testing

### Step 1: Generate Synthetic Data (`be/`)
Ensure PostgreSQL migrations (`alembic upgrade head`) and MongoDB `parcelLedger.scans` are ready, then run:
```powershell
python -m tests_2.generate_synthetic_data
```
*(Or run `python .\generate_synthetic_data.py` directly from `be\tests_2\`; use `--scale 0.01` for a 1% sample.)*

- Seeds `100` merchants and `100,000` shipments in PostgreSQL.
- Generates `be/tests_2/j1_1m.jsonl` (`1,000,000` rows) and `be/tests_2/j2_10k.jsonl` (`10,000` follow-up rows).

### Step 2: Run & Inspect in UI
1. Start the backend (`python main.py`) and open `fe/index.html`.
2. In **Batch Monitor**, upload `tests_2/j1_1m.jsonl` and wait for completion, then upload `tests_2/j2_10k.jsonl`.
3. Verify timelines in **Parcel Search** and totals in **Merchant Report**.
4. See observed timings and findings in [`results_and_observations.md`](./results_and_observations.md#2-tests_2--full-scale-live-database-workload).
