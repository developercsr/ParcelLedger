"""Background batch worker running outside the HTTP request lifecycle."""

import argparse
import logging
import queue
import threading
import time

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings
from app.db.models import Batch
from app.db.nosql import NoSQLScanStore
from app.db.sql import build_sql_engine, init_sql_schema, make_session_factory
from app.services.processor import BatchInterruptedError, BatchProcessor

logger = logging.getLogger(__name__)


class BatchWorker:
    """Serialized background worker processing queued batch jobs."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        nosql_store: NoSQLScanStore,
        chunk_size: int = 5000,
    ) -> None:
        self.session_factory = session_factory
        self.processor = BatchProcessor(
            session_factory=session_factory,
            nosql_store=nosql_store,
            chunk_size=chunk_size,
        )
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._in_flight: set[str] = set()
        self._in_flight_lock = threading.Lock()
        self._done_cond = threading.Condition(self._in_flight_lock)
        self._process_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()

    def start(self) -> None:
        """Start the background worker thread and recover any pending jobs."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._enqueue_pending_from_db()
        self._thread = threading.Thread(target=self._run_loop, name="parcel-batch-worker", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 0.5) -> None:
        """Stop the background worker thread and wake all waiters immediately."""
        self._stop_event.set()
        with self._done_cond:
            self._done_cond.notify_all()
        self._queue.put(None)
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None

    def enqueue(self, batch_id: str) -> None:
        """Queue a batch_id for background processing if not already queued/running."""
        with self._in_flight_lock:
            if batch_id in self._in_flight:
                return
            self._in_flight.add(batch_id)
        self._queue.put(batch_id)

    def wait_for_batch(self, batch_id: str, timeout: float | None = None) -> bool:
        """Block until batch_id finishes processing or shutdown starts."""
        deadline = (time.monotonic() + timeout) if timeout is not None else None
        with self._done_cond:
            while batch_id in self._in_flight and not self._stop_event.is_set():
                remaining = (deadline - time.monotonic()) if deadline is not None else None
                if remaining is not None and remaining <= 0:
                    return False
                self._done_cond.wait(timeout=remaining)
            return not self._stop_event.is_set() and batch_id not in self._in_flight

    def _enqueue_pending_from_db(self) -> None:
        with self.session_factory() as session:
            pending_ids = list(
                session.execute(
                    select(Batch.batch_id)
                    .where(Batch.status.in_(["PENDING", "RUNNING", "SCANS_STORED"]))
                    .order_by(Batch.submission_seq.asc())
                ).scalars()
            )
        for bid in pending_ids:
            self.enqueue(bid)

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                batch_id = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if batch_id is None:
                self._queue.task_done()
                break
            try:
                t0 = time.perf_counter()
                logger.info("worker_job_start batch_id=%s", batch_id)
                with self._process_lock:
                    res = self.processor.process_batch(
                        batch_id, should_stop=self._stop_event.is_set
                    )
                logger.info(
                    "worker_job_done batch_id=%s status=%s elapsed_s=%.4f",
                    batch_id,
                    res.status,
                    time.perf_counter() - t0,
                )
            except BatchInterruptedError:
                logger.info("worker_job_interrupted batch_id=%s (paused for shutdown)", batch_id)
            except Exception:
                logger.exception("Batch %s failed during background processing", batch_id)
            finally:
                with self._done_cond:
                    self._in_flight.discard(batch_id)
                    self._done_cond.notify_all()
                self._queue.task_done()

    def process_next_pending_sync(self) -> str | None:
        """Process the next pending batch synchronously (used by standalone CLI worker)."""
        with self.session_factory() as session:
            batch_id = session.execute(
                select(Batch.batch_id)
                .where(Batch.status.in_(["PENDING", "SCANS_STORED"]))
                .order_by(Batch.submission_seq.asc())
                .limit(1)
            ).scalar_one_or_none()
        if batch_id is None:
            return None
        with self._process_lock:
            self.processor.process_batch(batch_id)
        return batch_id


def main() -> None:
    """Standalone CLI entrypoint for running the batch worker outside the API process."""
    parser = argparse.ArgumentParser(description="Parcel Ledger standalone batch worker")
    parser.add_argument("--poll-interval", type=float, default=1.0, help="Polling interval in seconds")
    parser.add_argument("--once", action="store_true", help="Process pending jobs once and exit")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    settings = get_settings()
    engine = build_sql_engine(settings.sql_database_url)
    init_sql_schema(engine)
    session_factory = make_session_factory(engine)
    nosql_store = NoSQLScanStore(
        mongodb_uri=settings.mongodb_uri,
        db_name=settings.mongodb_db_name,
        collection_name=settings.mongodb_collection_name,
    )
    worker = BatchWorker(
        session_factory=session_factory,
        nosql_store=nosql_store,
        chunk_size=settings.batch_chunk_size,
    )

    logger.info("Standalone worker started (chunk_size=%d)", settings.batch_chunk_size)
    while True:
        try:
            processed_id = worker.process_next_pending_sync()
            if processed_id is None:
                if args.once:
                    break
                time.sleep(args.poll_interval)
        except KeyboardInterrupt:
            logger.info("Worker stopping on interrupt")
            break


if __name__ == "__main__":
    main()
