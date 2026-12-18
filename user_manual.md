# Parcel Ledger — User Manual (`v1.0`)

- **Version**: `v1.0` (`APP_VERSION=0.1.0`, `2026-12-18`)

<details open>
<summary><strong>Menu &amp; Navigation</strong></summary>

- [1. Requirements](#1-requirements)
- [2. Database &amp; Credentials Setup](#2-database--credentials-setup)
  - [PostgreSQL](#postgresql)
  - [MongoDB](#mongodb)
  - [Configure `.env` from `.env.example`](#configure-env-from-envexample)
- [3. Clone &amp; Install](#3-clone--install)
- [4. Database Migrations (Alembic)](#4-database-migrations-alembic)
- [5. Run the Application](#5-run-the-application)
- [Testing Manual](./testing_manual.md)
- [Data Model](./data_model.md)
- [Results &amp; Observations](./results_and_observations.md)
- [Benchmark](./benchmark.md)
- [Changelog](./CHANGELOG.md)
- [Project README](./README.md)

</details>

---

## 1. Requirements
- **Python**: `3.13` or above
- **PostgreSQL**: Running locally on port `5432`
- **MongoDB**: Running locally on port `27017` (MongoDB Compass optional)
- **Git**: Installed and available in your terminal

---

## 2. Database & Credentials Setup

### PostgreSQL
- Create database `parcelLedger`:
```sql
CREATE DATABASE "parcelLedger";
```
- Note your PostgreSQL username (e.g. `postgres`) and password.
- Connection string format:
```text
postgresql+psycopg://<username>:<password>@localhost:5432/parcelLedger
```

### MongoDB
- Start MongoDB on `localhost:27017` (database `parcelLedger` and collection `scans` initialize automatically on startup).
- Default local URI: `mongodb://localhost:27017`
- If MongoDB authentication is enabled:
```text
mongodb://<username>:<password>@localhost:27017/?authSource=admin
```

### Configure `.env` from `.env.example`
- Copy [`be/.env.example`](./be/.env.example) to `be/.env`, then replace `<username>` and `<password>` with your PostgreSQL and MongoDB credentials:
```powershell
copy .env.example .env
```
- Never commit `.env` to Git (`.gitignore` excludes it automatically).

```env
APP_NAME="Parcel Ledger API"
APP_VERSION="0.1.0"
DEBUG=false
API_V1_PREFIX="/api/v1"

HOST="<host>"        # e.g. 127.0.0.1
PORT=<port>          # e.g. 8000
LOG_LEVEL="<level>"  # e.g. INFO

SQL_DATABASE_URL="postgresql+psycopg://<username>:<password>@localhost:5432/parcelLedger"
MONGODB_URI="mongodb://<username>:<password>@localhost:27017/?authSource=admin"
# Or if local MongoDB has no authentication:
# MONGODB_URI="mongodb://localhost:27017"
MONGODB_DB_NAME="parcelLedger"
MONGODB_COLLECTION_NAME="scans"

BATCH_CHUNK_SIZE=5000
ENABLE_EMBEDDED_WORKER=true
UPLOAD_DIR="./uploads"
CORS_ORIGINS='["*"]'
```

---

## 3. Clone & Install

### Windows (PowerShell)
```powershell
git clone https://github.com/developercsr/ParcelLedger.git
cd ParcelLedger/be
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### Linux / WSL / macOS
```bash
git clone https://github.com/developercsr/ParcelLedger.git
cd ParcelLedger/be
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

---

## 4. Database Migrations (Alembic)
Run from `be/` after configuring `.env` to create all PostgreSQL tables and indexes (`alembic/versions/0001_initial_schema.py`):
```powershell
alembic current
alembic upgrade head
```
- `alembic upgrade head` applies all migrations cleanly to `SQL_DATABASE_URL`.

---

## 5. Run the Application

### Start Backend (`be/`)
```powershell
python main.py
```
- Verify server health at `http://127.0.0.1:8000/` (`{"ping":"pong"}`) and API docs at `http://127.0.0.1:8000/docs`.

### Open Frontend (`fe/index.html`)
- Open `fe/index.html` directly in your browser, or serve `fe/` locally:
```powershell
python -m http.server 5173 --bind 127.0.0.1 --directory ../fe
```
- Visit `http://127.0.0.1:5173` to use **Batch Monitor**, **Parcel Search**, and **Merchant Report**.

### Next: Testing
- Follow [`testing_manual.md`](./testing_manual.md) for both `tests_1` (fast fixture suite) and `tests_2` (full-scale 1M synthetic benchmark).
