"""FastAPI application entrypoint, logging, HTTP timing middleware, and lifecycle."""

import logging
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.routes import batches, health, merchants, parcels
from app.config import Settings, get_settings
from app.db.nosql import NoSQLScanStore
from app.db.sql import build_sql_engine, init_sql_schema, make_session_factory
from app.worker.runner import BatchWorker

http_logger = logging.getLogger("parcel_ledger.http")


def _configure_logging(level_name: str) -> None:
    level = getattr(logging, level_name.upper(), logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    logging.getLogger("parcel_ledger").setLevel(level)


def create_app(settings_override: Settings | None = None) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    settings = settings_override or get_settings()
    _configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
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

        app.state.settings = settings
        app.state.engine = engine
        app.state.session_factory = session_factory
        app.state.nosql_store = nosql_store
        app.state.worker = worker

        if settings.enable_embedded_worker:
            worker.start()

        try:
            yield
        finally:
            if settings.enable_embedded_worker:
                worker.stop(timeout=0.5)
            nosql_store.close()
            engine.dispose()

    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        debug=settings.debug,
        lifespan=lifespan,
    )

    @app.middleware("http")
    async def log_request_timing(request: Request, call_next):
        start = time.perf_counter()
        response = await call_next(request)
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        response.headers["X-Process-Time-Ms"] = f"{elapsed_ms:.2f}"
        http_logger.info(
            "%s %s -> %d (%.2fms)",
            request.method,
            request.url.path,
            response.status_code,
            elapsed_ms,
        )
        return response

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        http_logger.exception("Unhandled error on %s %s", request.method, request.url.path)
        return JSONResponse(
            status_code=500,
            content={"detail": f"Internal server error: {exc}"},
        )

    prefix = settings.api_v1_prefix
    app.include_router(health.router, prefix=prefix)
    app.include_router(batches.router, prefix=prefix)
    app.include_router(parcels.router, prefix=prefix)
    app.include_router(merchants.router, prefix=prefix)

    return app


app = create_app()
