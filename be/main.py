"""Root entrypoint for running the Parcel Ledger FastAPI server (`python main.py`)."""

import uvicorn

from app.config import get_settings
from app.main import app


@app.get("/", tags=["health"])
def root_ping() -> dict[str, str]:
    """Main route ping-pong check."""
    return {"ping": "pong"}


__all__ = ["app"]

if __name__ == "__main__":
    settings = get_settings()
    uvicorn.run(
        "main:app",
        host=settings.host,
        port=settings.port,
        log_level=settings.log_level.lower(),
        timeout_graceful_shutdown=1,
        timeout_keep_alive=1,
    )
