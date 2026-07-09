# app/main.py
"""FastAPI application factory.

The app is stateless: read-only data is loaded once at startup (in the lifespan
hook) and kept in memory, so pods scale horizontally with zero coordination.
Branch 1 wires the skeleton and /health only; the data load, /regions and
/analyze arrive in later feature branches.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.routes import health
from app.core.config import get_settings


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # One place to load read-only data once at boot. feature/data-pipeline loads the
    # bundled CSVs here and flips data_loaded to True; readiness gates on this flag.
    app.state.data_loaded = False
    yield
    # Nothing to tear down — everything lives in memory.


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version=settings.version,
        lifespan=lifespan,
    )
    app.include_router(health.router)
    return app


# Module-level instance so uvicorn / the container / K8s import a stable path
# (`app.main:app`), while create_app() lets tests build isolated instances.
app = create_app()
