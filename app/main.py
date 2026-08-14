# app/main.py
"""FastAPI application factory.

The app is stateless: read-only data is loaded once at startup (in the lifespan
hook) and kept in memory, so pods scale horizontally with zero coordination.
feature/data-pipeline wired the data load, /health and /regions; feature/carbon-calc
added /analyze; feature/carbon-aware-scheduling adds /forecast, which shares the same
Electricity Maps provider built below.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.routes import analyze, forecast, health, regions
from app.core.config import get_settings
from app.services import carbon_intensity
from app.services.data_loader import load_data

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()

    # One shared Electricity Maps client for the pod's lifetime (connection reuse + a
    # cache that would be pointless per-request). With no token configured this builds a
    # disabled provider: no client, no network, CSV averages only.
    app.state.intensity = carbon_intensity.from_settings(settings)

    # Load the bundled CSVs once, here at boot. On failure we don't crash the process:
    # data_loaded stays False so the /health readiness probe keeps K8s from routing
    # traffic to a pod that can't answer, and the traceback lands in the logs.
    try:
        app.state.store = load_data(settings.data_dir)
        app.state.data_loaded = True
    except Exception:
        logger.exception("startup data load failed from %s", settings.data_dir)
        app.state.store = None
        app.state.data_loaded = False
    yield
    # The CSV frames are just memory; only the HTTP client needs closing.
    await app.state.intensity.aclose()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version=settings.version,
        lifespan=lifespan,
    )
    app.include_router(health.router)
    app.include_router(regions.router)
    app.include_router(analyze.router)
    app.include_router(forecast.router)
    return app


# Module-level instance so uvicorn / the container / K8s import a stable path
# (`app.main:app`), while create_app() lets tests build isolated instances.
app = create_app()
